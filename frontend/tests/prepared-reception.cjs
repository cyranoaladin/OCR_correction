const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const url = process.env.ATELIER_RECETTE_URL;
assert.ok(url && new URL(url).port !== '8765', 'Fournir un isolat fictif.');

async function submit(page, workspace, group) {
  await page.getByLabel('Associer Prénom', { exact: true }).selectOption('2');
  await page.getByLabel('Associer Nom', { exact: true }).selectOption('1');
  await page.getByLabel('Associer Identifiant', { exact: true }).selectOption('0');
  await page.getByLabel('Les identifiants appartiennent au même domaine').check();
  await page.getByRole('button', { name: 'Afficher l’aperçu' }).click();
  await page.getByRole('cell', { name: '0007', exact: true }).waitFor();
  await page.getByRole('button', { name: 'Valider l’import' }).click();
  await page.getByText('Élèves enregistrés.', { exact: true }).waitFor();
  const state = await (await page.request.get(url + '/api/v1/state?workspace=' + workspace)).json();
  assert.ok(state.groups.some(item => item.name === group));
  return state;
}

function locationCopyId(value) {
  const match = /#\/copies\/(\d+)\//.exec(value);
  assert.ok(match, 'La fiche de la copie importée est ouverte.');
  return match[1];
}

async function privateReview(page, copyId, studentId, assessmentId) {
  const pdf = process.env.ATELIER_RECETTE_PAP;
  assert.ok(pdf?.startsWith('/tmp/atelier-') && pdf.endsWith('.pdf'));
  const get = async path => {
    const response = await page.request.get(url + '/api/v1' + path);
    assert.ok(response.ok(), `${path}: ${response.status()}`);
    return response.json();
  };
  const previous = await get('/copies/' + copyId);
  await page.goto(url + `/#/eleves/${studentId}?onglet=amenagements`);
  await page.getByText('Document non fourni à l’Atelier', { exact: true }).waitFor();
  await page.getByText('Recevoir un document restreint', { exact: true }).click();
  await page.getByLabel('Document source PDF').setInputFiles(pdf);
  await page.getByLabel('Provenance privée').fill('FICTIF-IMP-PAP-19');
  await page.getByRole('button', { name: 'Recevoir le PDF restreint' }).click();
  await page.getByRole('img', { name: 'Page 1 du document restreint' }).waitFor();
  await page.getByLabel('Élève proposé').selectOption(String(studentId));
  await page.getByLabel('Identité contrôlée sur la pièce').check();
  await page.getByLabel('Lecture du document contrôlée').check();
  await page.getByRole('button', { name: 'Enregistrer la revue de la source' }).click();
  await page.getByRole('heading', { name: 'Saisir une mesure' }).waitFor();
  await page.getByLabel('Disposition').selectOption('time_extension');
  await page.getByRole('combobox', { name: 'Case ou mention' }).selectOption('checked');
  await page.getByLabel('Colonne contrôlée').selectOption('premiere');
  await page.getByLabel('Discipline').selectOption('mathematiques');
  await page.getByLabel('État de la mesure').selectOption('confirmed');
  await page.getByLabel('Case ou mention et colonne relues sur la source').check();
  await page.getByLabel('Formulation utile fidèle à la source').fill('Prolonger le temps fictif.');
  for (const [label, value] of [['Gauche', '.1'], ['Haut', '.1'], ['Largeur', '.4'], ['Hauteur', '.12']]) {
    await page.getByLabel(label, { exact: true }).fill(value);
  }
  await page.getByRole('button', { name: 'Enregistrer la mesure' }).click();
  await page.getByText('Page 1 · Première · Case cochée · Version 1').waitFor();
  await page.goto(url + `/#/copies/${copyId}/correction`);
  await page.getByRole('link', { name: 'Conditions de correction' }).click();
  await page.getByLabel(/Prévue · v1 · Prolonger le temps fictif/).check();
  await page.getByLabel('Disposition effectivement appliquée').selectOption('applied');
  await page.getByRole('button', { name: 'Vérifier les conséquences' }).click();
  await page.getByText('Critères à réexaminer · aucun').waitFor();
  await page.getByRole('button', { name: 'Confirmer les conditions' }).click();
  await page.getByText('Application v1', { exact: false }).waitFor();
  const changed = await get('/copies/' + copyId);
  assert.deepEqual(changed.copy.score, previous.copy.score);
  const conditions = await get(`/pap/1/assessments/${assessmentId}/students/${studentId}`);
  assert.equal(conditions.version, 1);
  await page.getByRole('link', { name: 'Consulter le dossier restreint de l’élève' }).click();
  await page.getByRole('navigation', { name: 'Dossier élève' }).getByRole('link', { name: 'Résultats' }).click();
  await page.getByRole('heading', { name: 'Évaluations et résultats' }).waitFor();
  await page.reload();
  await page.getByRole('heading', { name: 'Évaluations et résultats' }).waitFor();
  assert.equal(await page.getByText('FICTIF-IMP-PAP-19').count(), 0);
}

(async () => {
  verifierBuild();
  await verifierBuildServi(url);
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1', executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome',
  });
  const context = await browser.newContext({ viewport: { width: 1280, height: 960 } });
  const blocked = [];
  await context.route('**/*', route => {
    if (new URL(route.request().url()).origin === new URL(url).origin) return route.continue();
    blocked.push(route.request().url());
    return route.abort();
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto(url);
    await page.getByRole('link', { name: 'Classes', exact: true }).click();
    const csv = 'Code local,Patronyme,Prénom de la recette,Champ ignoré\n0007,Garçon,Noé,FICTION';
    await page.getByLabel('Groupe si absent du CSV').fill('Fictif');
    await page.getByLabel('Contenu CSV').fill(csv);
    await page.getByRole('button', { name: 'Afficher l’aperçu' }).click();
    await page.getByText(/Choisissez des colonnes distinctes/).waitFor();
    await submit(page, 1, 'Fictif');
    await page.getByLabel('Groupe si absent du CSV').fill('Autre groupe fictif');
    await page.getByLabel('Contenu CSV').fill(csv);
    await page.getByRole('button', { name: 'Afficher l’aperçu' }).click();
    const state = await submit(page, 1, 'Autre groupe fictif');
    assert.equal(state.students.length, 1);
    assert.equal(state.students[0].groups.split(',').length, 2);
    const result = await page.request.post(url + '/api/v1/assessments', {
      headers: { 'X-Atelier': '1' }, data: {
        title: 'Évaluation de réception fictive', date: '2026-11-22',
        profile: 'Première EDS mathématiques', group_id: state.groups.find(item => item.name === 'Fictif').id,
      },
    });
    assert.ok(result.ok(), await result.text());
    const assessment = await result.json();
    await page.goto(url + '/#/');
    await page.getByRole('heading', { name: 'Travail à suivre' }).waitFor();
    await page.getByRole('link', { name: 'Barème à enregistrer' }).click();
    await page.getByRole('heading', { name: 'Références enregistrées' }).waitFor();
    await page.getByText('Ajoutez et enregistrez les critères du barème.').waitFor();
    await page.getByRole('link', { name: 'Réception', exact: true }).click();
    await page.getByLabel('Lot publié').selectOption('LOT-FICTIF');
    await page.getByLabel('Évaluation destinataire').selectOption(String(assessment.id));
    await page.getByText('PDF sources de la remise', { exact: true }).click();
    const sourceLink = page.getByRole('link', { name: 'Ouvrir le PDF source F1' });
    const pdf = await page.request.get(url + await sourceLink.getAttribute('href'));
    assert.equal(pdf.status(), 200);
    assert.equal((await pdf.body()).subarray(0, 4).toString(), '%PDF');
    const copy = page.getByRole('row').filter({ hasText: 'C1' });
    await copy.getByText('Pages et provenance', { exact: true }).click();
    await copy.getByRole('link', { name: 'Feuillet 2' }).waitFor();
    assert.match(await copy.getByText('Source F2, page 2', { exact: false }).innerText(), /Source F2, page 2/);
    await page.getByLabel('Copie examinée · C1').check();
    await page.getByLabel('Élève retenu pour C1').selectOption(String(state.students[0].id));
    await page.getByLabel('État des copies').selectOption('imported');
    await page.getByText('1 copie(s) sélectionnée(s) hors du filtre affiché.', { exact: false }).waitFor();
    await page.getByRole('button', { name: 'Vérifier la sélection' }).click();
    await page.getByText('1 attribution(s) choisie(s)', { exact: false }).waitFor();
    await page.getByText(/Copie C1 · 3 page\(s\).*0007/).waitFor();
    await page.getByRole('button', { name: 'Fermer l’aperçu' }).click();
    await page.getByLabel('État des copies').selectOption('');
    const before = await (await page.request.get(url + '/api/v1/assessments/' + assessment.id)).json();
    assert.equal(before.copies.length, 0);
    await page.getByRole('button', { name: 'Vérifier la sélection' }).click();
    await page.getByRole('button', { name: 'Confirmer les affectations' }).click();
    await page.getByRole('button', { name: 'Importer la sélection confirmée' }).waitFor();
    await page.reload();
    await page.getByRole('button', { name: 'Importer la sélection confirmée' }).waitFor();
    await page.getByRole('button', { name: 'Modifier la sélection' }).click();
    await page.getByLabel('Élève retenu pour C1').waitFor();
    assert.equal(await page.getByLabel('Élève retenu pour C1').inputValue(), String(state.students[0].id));
    await page.getByRole('button', { name: 'Vérifier la sélection' }).click();
    await page.getByRole('button', { name: 'Confirmer les affectations' }).click();
    const importation = page.waitForResponse(response => /\/api\/v1\/imports\/prepared\/LOT-FICTIF\/review\/\d+\/import\?/.test(response.url())
      && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Importer la sélection confirmée' }).click();
    const accepte = await importation;
    assert.equal(accepte.status(), 202, await accepte.text());
    await page.reload();
    await page.getByText('1 copie(s) importée(s)', { exact: false }).waitFor();
    const link = page.getByRole('link', { name: /^Ouvrir la copie \d+$/ });
    await link.click();
    await page.getByText('Provenance du lot préparé', { exact: true }).click();
    await page.getByText('Feuillet 2', { exact: false }).waitFor();
    assert.ok((await page.getByText('Feuillet 2', { exact: false }).innerText()).includes('Source F2'));
    await page.reload();
    await page.getByText('Provenance du lot préparé', { exact: true }).click();
    await page.getByText('Feuillet 3', { exact: false }).waitFor();
    const copyId = Number(locationCopyId(page.url()));
    if (process.env.ATELIER_RECETTE_PAP) await privateReview(page, copyId, state.students[0].id, assessment.id);
    assert.equal(blocked.length, 0);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ local: true, version: (await (await page.request.get(url + '/api/v1/health')).json()).version,
      identities: 1, memberships: 2, copy_count: 1, ordered_sources: ['F1:3', 'F2:2', 'F1:1'],
      source_preview: true, hidden_selection_visible_in_preflight: true, reference_status_visible: true,
      confirmation_reloaded: true, amended: true, import_reloaded: true,
      pap_and_history: Boolean(process.env.ATELIER_RECETTE_PAP), external_requests: 0 }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
