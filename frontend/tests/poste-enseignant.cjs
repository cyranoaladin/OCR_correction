const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const origine = new URL(process.env.ATELIER_RECETTE_URL || 'http://127.0.0.1:5189').origin;
const assessment = { id: 42, title: 'Devoir fictif', date: '2026-11-26', profile: 'Mathématiques', group_id: 1, version: 1, rubric: [] };
const group = { id: 1, name: 'Groupe fictif', year: '2026–2027' };
const state = { workspaces: [{id: 1, name: 'Espace local'}], groups: [group], students: [], assessments: [assessment], jobs: [] };
const dossier = { assessment, group, copies: [], pages: [], documents: [], roster: [], reference_status: {
  rubric: false, warnings: [], questions: [], mode: 'global', maximum: '0', bonus: '0', version: 1,
} };
const compte = { configured: true, project: 'projet-fictif', label: 'Projet fictif', stamp: 'version-projet' };
const budget = { limit: '2', used: '0', reserved: '0', remaining: '2', unknown: '0', unknown_attempts: 0, version: 1 };
const commercial = { provider: 'openai', account: compte, model: 'modele-fictif', models: ['modele-fictif'],
  qualified_models: ['modele-fictif'], available: true, reason: null, budget };

(async () => {
  verifierBuild();
  await verifierBuildServi(origine);
  const browser = await chromium.launch({ executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome', headless: false });
  try {
    const page = await browser.newPage({ viewport: {width: 390, height: 820} });
    page.setDefaultTimeout(5000);
    const contexte = '/api/v1/assessments/42/circuit';
    let instructions = null;
    let actif = false;
    let job = null;
    let verification = true;
    let budgetCourant = budget;
    let prevols = 0;
    let confirmations = 0;
    let depots = 0;
    let annulations = 0;
    let copieAjoutee = false;
    let essaiPerime = true;
    const exclue = {code:'C003', submission_id:3, reason:'Vérifiez la complétude.', repair_link:'/copies/3/lecture?cible=assemblage'};
    const preparation = () => ({ active: actif, url: actif ? '/circuit/42/' : null, instructions,
      readiness: {ready: Boolean(instructions), issues: instructions ? [] : ['Consignes JSON manquantes.'], copies: copieAjoutee ? 3 : 2,
        total_copies: 3, issue_links: {'Consignes JSON manquantes.': '/evaluations/42/circuit?cible=consignes'}, excluded: actif ? [] : [exclue]},
      copies_to_add: actif && !copieAjoutee ? [{...exclue, reason:null, repair_link:null, revision:'preuve-copie'}] : [] });

    await page.route('**/*', async route => {
      const requete = route.request();
      const url = new URL(requete.url());
      const methode = requete.method();
      const chemin = url.pathname;
      const json = (body, status = 200) => route.fulfill({ json: body, status });
      if (url.origin !== origine) return route.abort();
      if (chemin === '/circuit/42/') return route.fulfill({ contentType:'text/html', body:'<h1>Poste local de la copie fictive</h1>' });
      if (!chemin.startsWith('/api/v1/')) return route.continue();
      if (chemin === '/api/v1/state') return json(state);
      if (chemin === '/api/v1/assessments/42') return json({ ...dossier, circuit_active:actif });
      if (chemin === '/api/v1/jobs' && methode === 'GET') return json([{
        id:314159, kind:'read', provider:'openai', state:'outcome_unknown', created_at:'2026-11-26T12:30:00Z', single_send:true,
      }]);
      if (chemin === '/api/v1/providers/openai/qualification' && methode === 'GET') return json({ campaign:'core', jobs:[{
        id:1, fixture:'math', capability:'read', model:'modele-fictif', state:'succeeded', verified:true, estimated_consumption:'0.004',
      }] });
      if (chemin === contexte) return json(preparation());
      if (chemin === contexte + '/instructions' && methode === 'PUT') {
        assert.match(requete.postData(), /Toujours justifier/);
        instructions = {version: 1, instructions: ['Toujours justifier.']};
        return json(preparation());
      }
      if (chemin === contexte + '/preview' && methode === 'POST') return json({ ...preparation(), revision: 'version-preparation' });
      if (chemin === contexte + '/confirm' && methode === 'POST') {
        assert.deepEqual(requete.postDataJSON(), {revision:'version-preparation', excluded:['C003']});
        if (essaiPerime) { essaiPerime = false; return json({detail:'La préparation a changé. Reprenez l’aperçu.'}, 409); }
        actif = true;
        return json(preparation());
      }
      if (chemin === contexte + '/copies' && methode === 'POST') {
        assert.deepEqual(requete.postDataJSON(), {submission_id:3, revision:'preuve-copie'});
        copieAjoutee = true;
        return json({...preparation(), copy_added:'C003'});
      }
      if (chemin === contexte + '/verification/C01') return json({ ...commercial, budget:budgetCourant, available: verification,
        reason: verification ? null : 'Verrouillez la notation du professeur.', job });
      if (chemin === contexte + '/verification/C01/preview' && methode === 'POST') {
        prevols++;
        assert.deepEqual(requete.postDataJSON(), { model:'modele-fictif', estimate:'0.30' });
        return json({ model:'modele-fictif', estimate:'0.30', preview_token:'jeton-prevol', account:compte, budget:budgetCourant,
          pages:[{page_pdf:2,name:'p02_vue.jpg',sha256:'e'.repeat(64)}], references:{subject:'a'.repeat(64)},
          cost_estimate: null, maximum_sends:1, send_blocker:null });
      }
      if (chemin === contexte + '/verification/C01/confirm' && methode === 'POST') {
        confirmations++;
        assert.deepEqual(requete.postDataJSON(), { model:'modele-fictif', estimate:'0.30', preview_token:'jeton-prevol' });
        job = {id:7, model:'modele-fictif', state:'outcome_unknown', estimate:'0.30', calculated_cost_usd:null,
          consumption_unknown:true, error:null, deposit_pending:true,
          receipt:{request_id:'fictif',status:'outcome_unknown',consumption:null}};
        return json(job, 202);
      }
      if (chemin === contexte + '/verification/C01/deposit' && methode === 'POST') {
        depots++;
        assert.deepEqual(requete.postDataJSON(), { job_id:7 });
        job = { ...job, state:'succeeded', deposit_pending:false, consumption_unknown:false, calculated_cost_usd:'0.21' };
        return json(job);
      }
      if (chemin === contexte + '/verification/C01/cancel' && methode === 'POST') {
        annulations++;
        assert.deepEqual(requete.postDataJSON(), { job_id:6 });
        job = { ...job, state:'cancelled', can_cancel:false, restored_provider_hold:false };
        return json(job);
      }
      if (chemin === contexte + '/verification-qualification') return json({ ...commercial, job:null });
      return json({detail:'Route inattendue dans la recette'}, 404);
    });

    await page.goto(`${origine}/#/evaluations/42/documents`);
    await page.getByRole('link', {name:'Poste enseignant'}).click();
    await page.getByText('Consignes JSON manquantes.').first().waitFor();
    await page.getByText('2 copies prêtes sur 3', { exact: true }).waitFor();
    await page.getByText('Options avancées · JSON', { exact: true }).click();
    await page.getByLabel('Importer un JSON de consignes').setInputFiles({ name:'consignes.json', mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify({version:1,instructions:['Toujours justifier.']})) });
    await page.getByText('Consignes enregistrées.', { exact: true }).waitFor();
    await page.getByRole('button', {name:'Préparer l’ouverture'}).click();
    const confirmer = page.getByRole('button', {name:'Confirmer l’ouverture'});
    await confirmer.waitFor();
    assert.equal(await confirmer.isDisabled(), true);
    await page.getByRole('checkbox', {name:'Ouvrir sans C003'}).check();
    await page.getByRole('button', {name:'Confirmer l’ouverture'}).click();
    await page.getByText('La préparation a changé. Reprenez l’aperçu.', {exact:true}).waitFor();
    assert.equal(await page.getByRole('button', {name:'Confirmer l’ouverture'}).count(), 0);
    await page.getByRole('button', {name:'Préparer l’ouverture'}).click();
    await page.getByRole('checkbox', {name:'Ouvrir sans C003'}).check();
    await page.getByRole('button', {name:'Confirmer l’ouverture'}).click();
    await page.waitForURL(`${origine}/circuit/42/`);

    await page.goto(`${origine}/#/evaluations/42/correction`);
    await page.getByText('Les notes de cette évaluation sont dans le poste enseignant.').waitFor();
    assert.equal(await page.getByRole('link', {name:'Correction', exact:true}).count(), 0);
    assert.equal(await page.getByRole('link', {name:'Ouvrir le poste enseignant', exact:true}).getAttribute('href'), '/circuit/42/');
    await page.getByRole('link', {name:'Poste enseignant', exact:true}).click();
    await page.getByRole('button', {name:'Ajouter C003'}).click();
    await page.getByText('La copie C003 est ajoutée au poste.').waitFor();
    assert.equal(await page.getByRole('button', {name:'Ajouter C003'}).count(), 0);

    verification = false;
    await page.goto(`${origine}/#/evaluations/42/circuit?copie=C01`);
    await page.getByText('Verrouillez la notation du professeur.', {exact:true}).waitFor();
    assert.equal(prevols, 0);
    verification = true;
    job = {id:6, model:'modele-fictif', state:'paused', estimate:'0.30', calculated_cost_usd:null,
      consumption_unknown:false, error:null, deposit_pending:false, can_cancel:true, restored_provider_hold:true, receipt:null};
    await page.reload();
    await page.getByRole('button', {name:'Annuler l’envoi en attente'}).click();
    await page.getByText('Annulé', {exact:true}).waitFor();
    await page.getByText('Les références, les consignes et les scans des copies ouvertes sont figés.').waitFor();
    assert.equal(annulations, 1);
    assert.equal(prevols, 0);
    assert.equal(confirmations, 0);
    await page.getByLabel('Modèle de vérification').selectOption('modele-fictif');
    await page.getByLabel('Montant à prévoir pour cet envoi (USD)').fill('0,30');
    await page.getByRole('button', {name:'Préparer l’aperçu', exact:true}).click();
    await page.getByRole('link', {name:'Relire le scan'}).waitFor();
    assert.equal(await page.getByText('p02_vue.jpg', {exact:true}).isVisible(), false);
    await page.getByText('Détails techniques de l’aperçu', {exact:true}).click();
    await page.getByText('p02_vue.jpg', {exact:true}).waitFor();
    budgetCourant = { ...budget, reserved:'0.10', remaining:'1.90' };
    await page.getByText('Le projet ou le budget a changé.', {exact:false}).waitFor();
    assert.equal(await page.getByRole('button', {name:'Confirmer et lancer la vérification'}).isDisabled(), true);
    assert.equal(confirmations, 0);
    await page.getByRole('button', {name:'Fermer l’aperçu'}).click();
    await page.getByRole('button', {name:'Préparer l’aperçu', exact:true}).click();
    await page.getByRole('button', {name:'Confirmer et lancer la vérification'}).click();
    await page.getByText('Réponse non confirmée', {exact:true}).first().waitFor();
    assert.equal(await page.getByRole('button', {name:'Préparer l’aperçu', exact:true}).isDisabled(), true);
    await page.getByRole('button', {name:'Déposer la réponse reçue'}).click();
    assert.equal(await page.getByRole('link', {name:'Relire la copie dans le poste'}).getAttribute('href'), '/circuit/42/copie/C01');
    assert.equal(depots, 1);
    assert.equal(prevols, 2);
    assert.equal(confirmations, 1);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.goto(`${origine}/#/parametres`);
    const essais = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Essais avec OpenAI Responses API', exact: true }) });
    await essais.getByRole('button', { name: 'Préparer l’aperçu de l’essai' }).waitFor();
    await essais.getByRole('cell', { name: 'Réponse enregistrée · Résultat conforme au cas de référence', exact: true }).waitFor();
    assert.equal(await essais.getByText('Préparer le prévol API', { exact: true }).count(), 0);
    assert.equal(await essais.getByText('Oracle vérifié', { exact: false }).count(), 0);
    await page.goto(`${origine}/#/parametres/taches`);
    const traitement = page.getByRole('row').filter({ hasText: 'Lecture assistée' });
    await traitement.getByText('Réponse non confirmée', { exact: true }).waitFor();
    await traitement.getByText('Préparez un nouvel aperçu avant tout autre envoi.', { exact: true }).waitFor();
    const reference = traitement.getByText('Envoi n° 314159', { exact: true });
    assert.equal(await reference.isVisible(), false);
    await traitement.getByText('Détails techniques', { exact: true }).click();
    await reference.waitFor();
    console.log('Préparation de l’évaluation, aperçu, détails techniques et reçu vérifiés sur écran mobile.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
