const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
const assessment = Number(process.env.ATELIER_RECETTE_ASSESSMENT);
const student = Number(process.env.ATELIER_RECETTE_STUDENT);
const copy = Number(process.env.ATELIER_RECETTE_COPY);
const followups = process.env.ATELIER_RECETTE_PAP_FOLLOWUP === '1';
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.equal(target.port, '8832');
assert.ok(assessment && student && copy);
assert.ok(process.env.ATELIER_RECETTE_PAP.startsWith('/tmp/atelier-pap-'));

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  let outside = 0;
  let submissions = 0;
  const errors = [];
  try {
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== target.origin) { outside += 1; return route.abort(); }
      if (request.method() === 'POST' && /\/(?:jobs|providers)(?:\/|$)/.test(url.pathname)) {
        submissions += 1;
        return route.abort();
      }
      return route.continue();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const get = async path => {
      const response = await page.request.get(target.origin + '/api/v1' + path);
      assert.ok(response.ok(), `${path}: ${response.status()}`);
      return response.json();
    };
    const privatePage = target.origin + `/#/eleves/${student}?onglet=amenagements`;
    await page.goto(privatePage);
    await page.getByText('Document non fourni à l’Atelier', { exact: true }).waitFor();
    assert.deepEqual(await get('/jobs'), []);
    const accounts = await get('/providers');
    assert.equal(accounts.budget.limit, '0');
    assert.equal(accounts.openai.configured, false);
    assert.equal(accounts.chatgpt.configured, false);
    await page.getByText('Recevoir un document restreint', { exact: true }).click();
    await page.getByLabel('Document source PDF').setInputFiles(process.env.ATELIER_RECETTE_PAP);
    await page.getByLabel('Provenance privée').fill('BORDEREAU-STRICTEMENT-FICTIF');
    await page.getByRole('button', { name: 'Recevoir le PDF restreint' }).click();
    await page.getByRole('img', { name: 'Page 1 du document restreint' }).waitFor();
    await page.getByText('Association incertaine', { exact: true }).waitFor();
    const person = page.getByLabel('Élève proposé');
    const homonyms = await person.locator('option').allTextContents();
    assert.ok(homonyms.some(label => label.endsWith('· 001')));
    assert.ok(homonyms.some(label => label.endsWith('· 002')));
    await person.selectOption({ label: homonyms.find(label => label.endsWith('· 002')) });
    await person.selectOption(String(student));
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
    await page.getByLabel('Formulation utile fidèle à la source').fill('Temps majoré fictif uniquement.');
    for (const [label, value] of [['Gauche', '.1'], ['Haut', '.1'], ['Largeur', '.4'], ['Hauteur', '.12']]) {
      await page.getByLabel(label, { exact: true }).fill(value);
    }
    await page.getByRole('button', { name: 'Enregistrer la mesure' }).click();
    await page.getByText('Page 1 · Première · Case cochée · Version 1').waitFor();
    await page.goto(target.origin + `/#/copies/${copy}/correction`);
    await page.getByRole('link', { name: 'Conditions de correction' }).click();
    await page.getByRole('heading', { name: 'Conditions et aménagements' }).waitFor();
    await page.getByLabel(/Prévue · v1 · Temps majoré fictif/).check();
    await page.getByLabel('Disposition effectivement appliquée').selectOption('unknown');
    await page.getByRole('button', { name: 'Vérifier les conséquences' }).click();
    await page.getByText('Critères à réexaminer · aucun').waitFor();
    await page.getByRole('button', { name: 'Confirmer les conditions' }).click();
    await page.getByText('Application v1', { exact: false }).waitFor();
    await page.getByText('La réalisation de certaines mesures reste à vérifier.').waitFor();
    await page.getByText('Validation groupée des dispositions pratiques', { exact: true }).click();
    await page.getByLabel(/001 · v1/).check();
    await page.getByRole('button', { name: 'Préparer la confirmation groupée' }).click();
    await page.getByLabel(/Réalisation vérifiée/).check();
    await page.getByRole('button', { name: 'Confirmer les situations sélectionnées' }).click();
    await page.getByText('Application v2', { exact: false }).waitFor();
    await page.reload();
    await page.getByText('Mesures applicables confirmées', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Disposition effectivement appliquée').inputValue(), 'applied');
    const saved = await get(`/pap/1/assessments/${assessment}/students/${student}`);
    assert.equal(saved.version, 2);
    assert.deepEqual(saved.saved.rules, []);
    await page.getByRole('link', { name: 'Consulter le dossier restreint de l’élève' }).click();
    await page.getByText('Mesures confirmées dans le dossier').waitFor();
    await page.getByRole('navigation', { name: 'Dossier élève' }).getByRole('link', { name: 'Résultats' }).click();
    await page.getByRole('heading', { name: 'Évaluations et résultats' }).waitFor();
    assert.equal(await page.getByText('BORDEREAU-STRICTEMENT-FICTIF').count(), 0);
    if (followups) {
      await page.goto(target.origin + `/#/copies/${copy}/correction`);
      const criterion = page.locator('details.decision-card').filter({ has: page.getByText('C1', { exact: true }) });
      await criterion.locator('summary').click();
      await criterion.getByLabel('Date de la réponse orale').fill('2026-11-21');
      await criterion.getByLabel('Réponse constatée').fill('Preuve orale synthétique, deux racines expliquées.');
      await criterion.getByLabel('Réponse observée et rattachée à ce critère').check();
      await criterion.getByRole('button', { name: 'Enregistrer le constat oral' }).click();
      await criterion.getByText(/Preuve utilisée · constat oral/).waitFor();
      assert.equal((await get(`/copies/${copy}`)).copy.decisions.C1, undefined);
      await criterion.getByLabel('Points retenus').fill('1.5');
      await criterion.getByLabel('Motif de la décision').fill('La démarche est expliquée.');
      await criterion.getByRole('button', { name: 'Enregistrer les points' }).click();
      await criterion.getByText('Décision enregistrée.').waitFor();
      const scored = (await get(`/copies/${copy}`)).copy;
      assert.equal(scored.decisions.C1.oral_evidence_version, scored.oral_evidence.C1.version);
      await page.goto(privatePage);
      const dossiers = await get(`/pap/1/students/${student}`);
      const original = dossiers.documents[0].id;
      await page.getByLabel('Document à revoir').selectOption(original);
      const nextPerson = page.getByLabel('Élève proposé');
      const other = await nextPerson.locator('option').filter({ hasText: /· 002/ }).getAttribute('value');
      await nextPerson.selectOption(other);
      await page.getByLabel('Identité contrôlée sur la pièce').check();
      await page.getByLabel('Motif de la dissociation').fill('Association fictive corrigée sur identifiant.');
      await page.getByRole('button', { name: 'Vérifier les effets de la dissociation' }).click();
      await page.getByText(/application\(s\) conservée\(s\) dans l’historique/).waitFor();
      await page.getByRole('button', { name: 'Confirmer la dissociation historique' }).click();
      await page.waitForURL(`**/#/eleves/${other}?onglet=amenagements`);
      await page.getByText('Document à lire', { exact: true }).waitFor();
      const retrieved = await get(`/pap/1/students/${other}`);
      assert.notEqual(retrieved.documents[0].id, original);
      assert.equal((await page.request.get(`${target.origin}/api/v1/pap/1/documents/${original}/original`)).status(), 404);
      await page.goto(target.origin + `/#/evaluations/${assessment}/conditions?eleve=${student}`);
      await page.getByText('Conditions à réexaminer après dissociation', { exact: true }).waitFor();
      await page.getByText('Historique des conditions et justificatifs', { exact: true }).click();
      await page.getByText('Association fictive corrigée sur identifiant.', { exact: false }).waitFor();
    }
    assert.deepEqual(await get('/jobs'), []);
    assert.equal(submissions, 0);
    assert.equal(outside, 0);
    assert.deepEqual(errors, []);
    console.log('Chrome 8832 · document privé, homonymes contrôlés, case et colonne, application individuelle puis confirmation groupée, historique sans pièce, zéro envoi.'
      + (followups ? ' Constat oral sans points automatiques et dissociation historique avec retrait de l’ancien accès vérifiés.' : ''));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
