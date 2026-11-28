// Recette réelle du poste avec simulation à la seule frontière HTTP du fournisseur.
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const racine = path.resolve(__dirname, '../..');
const python = path.join(racine, '.venv/bin/python');
const modele = 'gpt-6-astra';
const programme = `
import json, os, socket, sys, threading, time
import httpx, uvicorn
from atelier import providers
from atelier.api import create_app
from atelier.jobs import claim
from atelier.worker import process

sock = socket.socket()
sock.bind(('127.0.0.1', 0))
port = sock.getsockname()[1]
os.environ['ATELIER_PORT'] = str(port)
os.environ['ATELIER_PURGE_REGISTRY'] = sys.argv[1] + '/registre'
providers._secret_service_available = lambda: False

responses_sent = 0

def simulated(request):
    global responses_sent
    assert request.url.host == 'api.openai.com'
    if request.method == 'GET' and request.url.path.endswith('/models'):
        return httpx.Response(200, json={'data': [{'id': 'gpt-6-astra'}]})
    data = json.loads(request.content)
    context = json.loads(data['input'][0]['content'][0]['text'])
    assert 'COMMENTAIRE PRIVE' not in str(data) and 'FAMILLEFICTIVE' not in str(data)
    assert data['store'] is False and len(data['input'][0]['content']) > 1
    result = {'criteres': [{'id': c['id'], 'unites': c['max_unites'], 'statut': 'valide',
                            'preuve': 'La réponse x = 2 est visible.', 'page_pdf': context['page_numbers'][0]}
                           for q in context['questions'] for c in q['criteres']]}
    responses_sent += 1
    usage = {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120}
    if responses_sent == 4:  # Première copie du lot : écritures aux deux durées.
        usage.update(input_tokens=12000, output_tokens=400, total_tokens=12400,
                     input_tokens_details={'cached_tokens': 4000, 'cache_write_tokens': 7000,
                                           'cache_write_tokens_details': {'ttl_30m_tokens': 3000, 'ttl_12h_tokens': 4000}})
    elif responses_sent != 5:  # Dernière copie du lot : décomposition absente.
        usage['input_tokens_details'] = {'cached_tokens': 0, 'cache_write_tokens': 0}
    return httpx.Response(200, headers={'x-request-id': 'recette-circuit'}, json={
        'id': 'resp_recette_circuit', 'model': 'gpt-6-astra', 'status': 'completed', 'service_tier': 'default',
        'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(result)}]}],
        'usage': usage,
    })

providers._http_client = lambda: httpx.Client(transport=httpx.MockTransport(simulated))
app = create_app(sys.argv[1] + '/donnees')
store = app.state.store

def work():
    while True:
        with store.transaction(write=True) as conn:
            job = claim(conn)
        if job:
            process(store, job)
        else:
            time.sleep(.08)

threading.Thread(target=work, daemon=True).start()
print(port, flush=True)
uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False)).run(sockets=[sock])
`;

async function attendre(test, description) {
  for (let essai = 0; essai < 100; essai += 1) {
    const valeur = await test();
    if (valeur) return valeur;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`Délai dépassé — ${description}`);
}

async function verifier(page, origine) {
  const headers = { 'X-Atelier': '1' };
  const api = async (url, options = {}) => {
    const response = await page.request.fetch(origine + '/api/v1' + url, { headers, ...options });
    assert.ok(response.ok(), `${options.method || 'GET'} ${url}: ${response.status()} ${(await response.text()).slice(0, 420)}`);
    return response.json();
  };
  const envoyer = (url, data, method = 'POST') => api(url, { method, data });
  assert.ok((await page.goto(origine)).ok());
  assert.deepEqual((await api('/state')).assessments, []);

  await page.getByRole('button', { name: 'Essayer le poste sur une évaluation fictive' }).click();
  await page.waitForURL('**/circuit/*/');
  assert.equal(await page.locator('[data-copie-ligne]').count(), 2);
  await page.getByRole('link', { name: 'Noter la copie' }).first().click();
  await page.locator('[name="points_Q1"]').waitFor();
  await page.evaluate(() => sessionStorage.removeItem('atelier-workspace'));
  await page.goto(origine);
  assert.deepEqual((await api('/state')).assessments, []);

  await envoyer('/students/import', { year: '2026-2027', csv: 'student_id;nom;prenom;classe\n001;FAMILLEFICTIVE;Jean;Groupe de recette\n002;ALPHAFICTIVE;Lina;Groupe de recette\n003;BETAFICTIVE;Milo;Groupe de recette' });
  await page.goto(origine + '/#/evaluations/nouvelle');
  await page.getByLabel('Titre', { exact: true }).fill('Calcul de production');
  await page.getByRole('button', { name: 'Créer l’évaluation', exact: true }).click();
  await page.waitForURL('**/#/evaluations/*/documents');
  const identifier = Number(page.url().match(/evaluations\/(\d+)\/documents/)[1]);
  const evaluation = `/assessments/${identifier}`;
  const eleves = (await api('/state')).students;
  const eleve = eleves.find(item => item.prenom === 'Jean');

  await page.getByLabel('Fichier de référence').setInputFiles({
    name: 'sujet.txt', mimeType: 'text/plain', buffer: Buffer.from('Résoudre x + 3 = 5.'),
  });
  await page.getByText('Document ajouté.', { exact: true }).waitFor();
  await page.getByRole('link', { name: 'sujet.txt', exact: true }).waitFor();

  const scan = execFileSync(python, ['-c', 'from PIL import Image,ImageDraw; import sys; im=Image.new("RGB",(480,250),"white"); ImageDraw.Draw(im).text((45,55),"x = 2",fill="black"); im.save(sys.stdout.buffer,"PNG")']);
  for (const [kind, fichier, contenu] of [['reference', 'corrige.txt', 'La solution est x = 2.'], ['scan', 'copie.png', scan]]) {
    const job = await api(evaluation + (kind === 'scan' ? '/upload' : '/documents'), {
      method: 'POST', multipart: { kind, file: { name: fichier, mimeType: kind === 'scan' ? 'image/png' : 'text/plain', buffer: Buffer.from(contenu) } },
    });
    const fini = await attendre(async () => {
      const travail = await api(`/jobs/${job.id}`);
      assert.notEqual(travail.state, 'failed', travail.error);
      return travail.state === 'succeeded' ? travail : null;
    }, kind);
    if (kind === 'scan') {
      const [pageId] = fini.result.page_ids;
      const copie = await envoyer(evaluation + '/copies', { student_id: eleve.id, complete: true, page_ids: [pageId] });
      await envoyer(`/copies/${copie.id}`, { version: copie.version, masks: [{ page_id: pageId, approved: true, boxes: [] }] }, 'PATCH');
    }
  }
  for (const [index, prenom] of ['Lina', 'Milo'].entries()) {
    const scanLot = execFileSync(python, ['-c', 'from PIL import Image,ImageDraw; import sys; im=Image.new("RGB",(480,250),"white"); ImageDraw.Draw(im).text((45,55),sys.argv[1],fill="black"); im.save(sys.stdout.buffer,"PNG")', `x = 2, copie fictive ${index + 2}`]);
    const job = await api(evaluation + '/upload', { method: 'POST', multipart: { kind: 'scan', file: {
      name: `copie-lot-${index + 2}.png`, mimeType: 'image/png', buffer: scanLot,
    } } });
    const [pageId] = (await attendre(async () => {
      const travail = await api(`/jobs/${job.id}`);
      assert.notEqual(travail.state, 'failed', travail.error);
      return travail.state === 'succeeded' ? travail : null;
    }, `scan de lot ${index + 2}`)).result.page_ids;
    const copie = await envoyer(evaluation + '/copies', { student_id: eleves.find(item => item.prenom === prenom).id, complete: true, page_ids: [pageId] });
    await envoyer(`/copies/${copie.id}`, { version: copie.version, masks: [{ page_id: pageId, approved: true, boxes: [] }] }, 'PATCH');
  }
  const { assessment } = await api(evaluation);
  await envoyer(evaluation + '/rubric', { version: assessment.version, subject: 'Résoudre x + 3 = 5.', reference: 'La solution est x = 2.',
    expected_maximum: '1', rubric: [{ id: 'Q1-C1', question: 'Q1', label: 'Valeur correcte', max: '1' }] }, 'PUT');
  await envoyer('/providers', { api_key: 'cle-fictive-recette', project: 'proj_recette' }, 'PUT');
  const budget = (await api('/providers')).budget;
  await envoyer('/budget', { provider: 'openai', limit: '3', version: budget.version }, 'PUT');

  await page.goto(`${origine}/#/evaluations/${identifier}/documents?cible=sujet`);
  await page.reload();
  await page.waitForFunction(() => document.activeElement.id === 'regler-sujet');
  await page.getByText('Texte relu et enregistré', { exact: true }).first().waitFor();
  assert.equal(await page.getByText('Texte relu et enregistré', { exact: true }).count(), 2);
  await page.goto(`${origine}/#/evaluations/${identifier}/circuit`);
  await page.getByText('3 copies prêtes sur 3', { exact: true }).waitFor();
  await page.getByRole('link', { name: 'Ajoutez les consignes de vérification.' }).click();
  await page.waitForFunction(() => document.activeElement.id === 'regler-consignes');
  await page.getByLabel('Consigne 1', { exact: true }).fill('Accepter les méthodes équivalentes.');
  await page.getByLabel('Modèle de consigne').selectOption({ label: 'Indiquer la page et le passage qui justifient chaque crédit proposé.' });
  await page.getByRole('button', { name: 'Insérer le modèle' }).click();
  await page.getByRole('button', { name: 'Monter la consigne 2' }).click();
  assert.match(await page.getByLabel('Consigne 1', { exact: true }).inputValue(), /page et le passage/);
  await page.getByRole('button', { name: 'Enregistrer les consignes' }).click();
  await page.getByText('Consignes enregistrées.', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Préparer l’ouverture' }).click();
  await page.getByRole('button', { name: 'Confirmer l’ouverture' }).click();
  await page.waitForURL(`**/circuit/${identifier}/`);
  await page.locator('[data-copie-ligne="C001"]').getByRole('link', { name: /Noter la copie/ }).click();
  const cheminCopie = new URL(page.url()).pathname;
  const code = cheminCopie.split('/').at(-1);
  await page.locator('input[name="points_Q1"]').fill('0');
  await page.locator('textarea[name="commentaire_Q1"]').fill('COMMENTAIRE PRIVE');
  const cePost = page.waitForResponse(response => /\/saisie(?:\?|$)/.test(response.url()) && response.request().method() === 'POST');
  await page.locator('button[value="preparer_verrouillage"]').click();
  const saisie = await cePost;
  assert.equal(saisie.status(), 303, `${(await saisie.request().allHeaders()).origin} / ${(await saisie.request().allHeaders())['sec-fetch-site']}`);
  await page.locator('form[action*="/verrouiller"] button').click();

  await page.goto(`${origine}/#/evaluations/${identifier}/circuit`);
  const panneau = nom => page.locator('section').filter({ has: page.getByRole('heading', { name: nom, exact: true }) });
  const qualification = panneau('Essai sur une copie fictive');
  await qualification.getByRole('button', { name: 'Charger le catalogue du projet' }).click();
  await qualification.getByLabel('Modèle à essayer').selectOption(modele);
  await qualification.getByLabel('Montant à prévoir pour l’essai (USD)').fill('0,50');
  await qualification.getByRole('button', { name: 'Préparer l’essai fictif' }).click();
  await qualification.getByRole('button', { name: 'Lancer l’essai fictif' }).click();
  await qualification.getByText('Terminé', { exact: true }).waitFor();
  const suivi = qualification.locator('[data-circuit-verification-job]');
  const etatEssai = await api(evaluation + '/circuit/verification-qualification');
  const montantLocal = valeur => valeur.replace('.', ',') + ' USD';
  const estimation = etatEssai.job.receipt.cost_estimate;
  assert.equal(typeof estimation, 'string', 'Le reçu doit contenir le devis scellé.');
  await suivi.getByText('Estimation avant envoi · ' + montantLocal(estimation), { exact: true }).waitFor();
  await suivi.getByText('Somme réservée · 0,5 USD', { exact: true }).waitFor();
  await suivi.getByText('Coût calculé sur usage · 0,002 USD', { exact: true }).waitFor();
  await suivi.getByText('Facturation fournisseur · non vérifiée', { exact: true }).waitFor();
  await suivi.locator('summary').click();
  await suivi.getByText('Jetons lus en cache · 0', { exact: true }).waitFor();
  await suivi.getByText('Jetons écrits en cache · 0', { exact: true }).waitFor();
  assert.equal(etatEssai.budget.used, '0.002');
  assert.equal(etatEssai.budget.reserved, '0');
  await suivi.locator('summary').click();
  const defaut = (await api('/providers')).openai.default_models.verify;
  await envoyer('/providers/openai/default-model', { model: modele, capability: 'verify', version: defaut.version }, 'PUT');
  const retour = origine + cheminCopie + '?etat=toutes';
  await page.goto(retour);
  const confirmations = [];
  page.on('request', request => {
    const match = new URL(request.url()).pathname.match(/\/circuit\/verification\/([^/]+)\/confirm$/);
    if (match && request.method() === 'POST') confirmations.push(match[1]);
  });
  const interactions = [];
  const agir = async (action, appliquer) => { await appliquer(); interactions.push(action); };
  const verification = panneau(`Vérification IA · copie ${code}`);
  await agir('ouvrir la vérification', () => page.locator('[data-circuit-verification]').click());
  await verification.getByRole('link', { name: 'Relire le scan' }).waitFor();
  assert.equal(await verification.getByLabel('Modèle de vérification').inputValue(), modele);
  assert.ok(Number(await verification.getByLabel('Montant à prévoir pour cet envoi (USD)').inputValue()) > 0);
  assert.deepEqual(confirmations, []);
  assert.equal((await api(evaluation + '/circuit/verification/' + code)).job, null);
  await agir('confirmer l’envoi', () => verification.getByRole('button', { name: 'Confirmer et lancer la vérification' }).click());
  await page.waitForURL(retour);
  const preferences = await page.evaluate(id => JSON.parse(localStorage.getItem(`atelier:verif:${id}`)), identifier);
  const statutVerifie = await api(evaluation + '/circuit/verification/' + code);
  assert.deepEqual(preferences, { evaluation_id: statutVerifie.evaluation_id, stamp: statutVerifie.account.stamp,
    model: modele, reserve: statutVerifie.job.estimate });
  await agir('confronter le résultat', () => page.getByRole('button', { name: 'Confronter à la vérification IA' }).click());
  await page.waitForURL(origine + cheminCopie + '/arbitrage?etat=toutes');
  assert.deepEqual(confirmations, [code]);
  assert.equal(interactions.length, 3);
  console.log(JSON.stringify({ parcours: 'copie verrouillée → confrontée', avant: 6, apres: interactions.length,
    interactions, confirmations: confirmations.length, fileConservee: 'toutes' }));
  await page.getByText('Écarter cette vérification IA', { exact: true }).click();
  const miseAEcart = page.locator('form[action*="/annuler-confrontation"]');
  await miseAEcart.getByRole('textbox', { name: 'Motif' }).fill('La preuve a été localisée sur une mauvaise page.');
  await miseAEcart.getByRole('button', { name: 'Écarter la vérification' }).click();
  assert.ok(await page.getByRole('button', { name: 'Confronter à la vérification IA' }).isDisabled());
  await page.locator('[data-circuit-verification]').click();
  await verification.getByText('La vérification a été écartée. Vous pouvez préparer une nouvelle vérification.').waitFor();
  await verification.getByRole('link', { name: 'Relire le scan' }).waitFor();
  assert.deepEqual(confirmations, [code]);
  await verification.getByRole('button', { name: 'Confirmer et lancer la vérification' }).click();
  await page.waitForURL(retour);
  assert.deepEqual(confirmations, [code, code]);
  await page.getByRole('button', { name: 'Confronter à la vérification IA' }).click();
  const decision = page.locator('[data-arbitrages-en-attente]');
  await decision.locator('input[value="accepter"]').check();
  await decision.getByRole('textbox', { name: 'Motif' }).fill('La réponse est justifiée sur le scan.');
  await decision.getByRole('button', { name: 'Enregistrer la décision' }).click();
  await page.getByRole('link', { name: 'Note finale et bilan', exact: true }).click();
  const relevé = async () => {
    const response = await page.request.get(`${origine}/api/v1${evaluation}/circuit/resultats.csv`);
    assert.ok(response.ok());
    assert.match(response.headers()['content-disposition'], /saisie_pronote\.csv/);
    const csv = await response.body();
    assert.equal(csv.subarray(0, 3).toString('hex'), 'efbbbf');
    return csv.toString('utf8');
  };
  assert.match(await relevé(), /FAMILLEFICTIVE;Jean;;non validée/);
  await page.locator('[data-modifier-retours]').click();
  await page.getByRole('textbox', { name: 'Appréciation', exact: true }).fill('Bonne résolution de l’équation.');
  await page.getByRole('button', { name: 'Enregistrer les retours' }).click();
  await page.locator('form[action*="/valider-bilan"] button').click();
  await page.getByRole('link', { name: 'Aperçu élève', exact: true }).click();
  const texte = await page.locator('main').innerText();
  assert.match(texte, /Bonne résolution de l’équation/);
  assert.match(texte, /20,00/);
  assert.match(texte, /Bilan validé/);
  assert.match(await relevé(), /FAMILLEFICTIVE;Jean;20,00;validée/);
  const pdf = await page.request.get(`${origine}/api/v1${evaluation}/circuit/resultats`);
  assert.equal(pdf.headers()['content-type'], 'application/pdf');
  assert.equal((await pdf.body()).subarray(0, 4).toString(), '%PDF');

  const codesLot = ['C002', 'C003'];
  for (const copie of codesLot) {
    await page.goto(`${origine}/circuit/${identifier}/copie/${copie}?etat=attente_ia`);
    await page.locator('[name="points_Q1"]').fill('0');
    await page.locator('button[value="preparer_verrouillage"]').click();
    await page.locator('form[action*="/verrouiller"] button').click();
  }
  const fileAttente = `${origine}/circuit/${identifier}/?etat=attente_ia`;
  await page.goto(fileAttente);
  await page.getByRole('link', { name: 'Vérifier plusieurs copies' }).click();
  const lot = panneau('Vérifier plusieurs copies');
  for (const copie of codesLot) await lot.getByRole('checkbox', { name: `Copie ${copie}`, exact: true }).check();
  assert.deepEqual(confirmations, [code, code]);
  await lot.getByRole('button', { name: 'Préparer la vérification de 2 copies' }).click();
  const adresseLot = page.url();
  for (const [index, copie] of codesLot.entries()) {
    const apercu = panneau(`Vérification IA · copie ${copie}`);
    if (index) {
      // Le travail précédent peut actualiser le budget. Le montant affiché doit
      // correspondre à la nouvelle situation avant la confirmation suivante.
      await lot.getByText('Terminé', { exact: true }).waitFor();
      const { budget: budgetCourant } = await api(evaluation + '/circuit/verification/' + copie);
      await apercu.getByText(`disponible ${budgetCourant.remaining.replace('.', ',')} USD`, { exact: false }).waitFor();
    }
    await apercu.getByRole('link', { name: 'Relire le scan' }).waitFor();
    assert.equal(page.url(), adresseLot);
    assert.deepEqual(confirmations, [code, code, ...codesLot.slice(0, index)]);
    assert.equal((await api(evaluation + '/circuit/verification/' + copie)).job, null);
    await apercu.getByRole('button', { name: 'Confirmer et lancer la vérification' }).click();
    await lot.getByRole('link', { name: `Ouvrir ${copie}` }).waitFor();
  }
  assert.deepEqual(confirmations, [code, code, ...codesLot]);
  const suiviLot = lot.getByRole('list', { name: 'Suivi des envois confirmés' });
  await attendre(async () => (await suiviLot.getByText('Terminé', { exact: true }).count()) === codesLot.length, 'lot terminé');
  assert.deepEqual((await api(evaluation + '/circuit/verification-queue')).codes, []);
  await lot.getByRole('link', { name: 'Reprendre la file de correction' }).click();
  await page.waitForURL(fileAttente);
  console.log(JSON.stringify({ parcours: 'lot sur une page', copies: codesLot, confirmations: confirmations.slice(2), fileConservee: 'attente_ia' }));
  for (const [index, copie] of codesLot.entries()) {
    await page.goto(`${origine}/#/evaluations/${identifier}/circuit?copie=${copie}`);
    const recu = panneau(`Vérification IA · copie ${copie}`).locator('[data-circuit-verification-job]');
    await recu.getByText('Terminé', { exact: true }).waitFor();
    await recu.locator('summary').click();
    if (index === 0) {
      await recu.getByText('Coût calculé sur usage · 0,1715 USD', { exact: true }).waitFor();
      await recu.getByText('Jetons lus en cache · 4000', { exact: true }).waitFor();
      await recu.getByText('Jetons écrits en cache · 7000', { exact: true }).waitFor();
      await recu.getByText('Dont écritures à 30 min · 3000', { exact: true }).waitFor();
      await recu.getByText('Dont écritures à 12 h · 4000', { exact: true }).waitFor();
    } else {
      await recu.getByText('Coût calculé sur usage · indisponible', { exact: true }).waitFor();
      assert.equal(await recu.getByText(/Jetons (lus|écrits) en cache/).count(), 0);
      assert.equal(await recu.getByText(/Le service n’a pas confirmé le résultat/).count(), 0);
    }
  }
}

async function main() {
  verifierBuild();
  const dossier = fs.mkdtempSync(path.join(os.tmpdir(), 'poste-production-recette-'));
  const env = { ...process.env, PYTHONPATH: path.join(racine, 'backend'), PYTHONDONTWRITEBYTECODE: '1' };
  delete env.OPENAI_API_KEY;
  const serveur = spawn(python, ['-u', '-c', programme, dossier], { cwd: racine, env });
  serveur.stderr.pipe(process.stderr);
  const lignes = readline.createInterface({ input: serveur.stdout });
  let navigateur;
  try {
    const port = await new Promise((resolve, reject) => {
      lignes.once('line', resolve);
      serveur.once('error', reject);
      serveur.once('exit', code => reject(new Error(`Serveur arrêté (${code}).`)));
    });
    assert.match(port, /^\d+$/);
    const origine = `http://127.0.0.1:${port}`;
    await attendre(async () => (await fetch(origine).catch(() => null))?.ok, 'démarrage');
    await verifierBuildServi(origine);
    navigateur = await chromium.launch({ executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome', headless: true });
    const page = await navigateur.newPage();
    page.setDefaultTimeout(12000);
    await page.route('**/*', route => new URL(route.request().url()).origin === origine ? route.continue() : route.abort());
    await verifier(page, origine);
    console.log('Groupe, imports, ouverture, verrouillage, qualification, vérification API et restitution validés.');
  } finally {
    await navigateur?.close();
    lignes.close();
    if (serveur.exitCode === null && serveur.signalCode === null) {
      await new Promise(resolve => { serveur.once('close', resolve); serveur.kill(); });
    }
    fs.rmSync(dossier, { recursive: true, force: true });
  }
}

main().catch(erreur => { console.error(erreur); process.exitCode = 1; });
