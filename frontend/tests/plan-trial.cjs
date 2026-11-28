const assert = require('node:assert/strict');
const { mkdirSync, realpathSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

(async () => {
  const target = new URL(process.env.ATELIER_RECETTE_URL);
  const dataRoot = realpathSync(process.env.ATELIER_DATA);
  assert.ok(target.protocol === 'http:' && target.hostname === '127.0.0.1' && target.port === process.env.ATELIER_PORT
    && target.port !== '8765' && dataRoot.startsWith('/tmp/'), 'La suite attend une instance locale temporaire distincte.');
  const base = target.origin;
  verifierBuild();
  await verifierBuildServi(base);
  const proofs = resolve(process.env.ATELIER_RECETTE_PROOFS || '/tmp/atelier-plan-trial-proof');
  mkdirSync(proofs, { recursive: true });
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    ...(process.env.ATELIER_RECETTE_BROWSER ? { executablePath: process.env.ATELIER_RECETTE_BROWSER } : {}),
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const seed = await page.request.post(base + '/api/v1/demo', { headers: { 'X-Atelier': '1' } });
    assert.ok(seed.ok());
    const demo = await seed.json();
    const state = await (await page.request.get(base + '/api/v1/state?workspace=' + demo.workspace_id)).json();
    const math = await (await page.request.get(base + '/api/v1/assessments/' + demo.assessment_id)).json();
    const nsi = state.assessments.find(assessment => assessment.profile === 'Première EDS NSI');
    const python = await (await page.request.get(base + '/api/v1/assessments/' + nsi.id)).json();
    const copies = { math: demo.copy_id, python: python.copies[0].id };
    const otherCopy = math.copies.find(copy => copy.id !== copies.math);
    let accountId = null;
    let allowed = false;
    let plan = null;
    let planStarts = 0;
    let previews = 0;
    let simulatedJobs = 0;
    const forbidden = [];
    const model = 'Modele-fictif-de-recette';
    const testAccount = 'recette-fictive';
    const jobId = 9001;

    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== base) { forbidden.push(request.method() + ' ' + url.origin); return route.abort(); }
      if (url.pathname === '/api/v1/providers') return route.fulfill({ json: {
        openai: { configured: false, qualified: {} },
        chatgpt: {
          configured: Boolean(accountId && allowed),
          active_account: allowed ? accountId : null,
          accounts: accountId ? [{
            id: accountId, email: 'recette@example.invalid', connected: allowed,
            plan_allowed: allowed, session: allowed ? 'ready' : 'reauthorize',
          }] : [],
          qualified: {}, plan_trial: plan,
          plan_trial_candidates: {
            math: [{ copy_id: copies.math, assessment_id: demo.assessment_id }],
            python: [{ copy_id: copies.python, assessment_id: nsi.id }],
          },
          usage_url: 'https://chatgpt.com/settings/usage',
          signin: { state: 'idle' },
        },
        budget: { limit: '0', remaining: '0', used: '0', reserved: '0' },
      } });
      if (url.pathname === '/api/v1/providers/chatgpt/models') return route.fulfill({ json: { models: [model] } });
      if (url.pathname === '/api/v1/providers/chatgpt/plan-trial') {
        const body = request.postDataJSON();
        assert.deepEqual(body, { model, account_id: testAccount, copies, plan_only_confirmed: true });
        planStarts++;
        plan = {
          model, account_id: testAccount, copies, started_at: '2026-11-21T12:00:00Z',
          used: 0, remaining: 6, reserved: 0, limit: 6, current_account: true, first_inference_succeeded: false,
        };
        return route.fulfill({ json: plan });
      }
      const copyJob = url.pathname.match(/^\/api\/v1\/copies\/(\d+)\/jobs(\/preview)?$/);
      if (copyJob) {
        const body = request.postDataJSON();
        assert.equal(Number(copyJob[1]), copies.math);
        assert.ok(Number.isInteger(body.version) && body.version > 0);
        assert.deepEqual(body, {
          version: body.version, kind: 'read', provider: 'chatgpt', model, estimate: '0', plan_trial: true,
        });
        if (copyJob[2]) {
          previews++;
          return route.fulfill({ json: { tasks: 1, pages: 1, criteria: [], payload: { page_ids: ['FICTIF'], language: 'fr' } } });
        }
        simulatedJobs++;
        plan.used = 1; plan.remaining = 5; plan.first_inference_succeeded = true;
        return route.fulfill({ status: 202, json: { id: jobId, state: 'queued' } });
      }
      if (url.pathname === '/api/v1/jobs/' + jobId) return route.fulfill({ json: { id: jobId, state: 'awaiting_review' } });
      if (request.method() === 'GET' && ['/api/v1/providers/openai/qualification',
        '/api/v1/providers/openai/student-summary'].includes(url.pathname)) {
        return route.continue();
      }
      if (url.pathname.includes('/providers/') || (url.pathname === '/api/v1/budget' && request.method() === 'PUT')) {
        forbidden.push(request.method() + ' ' + url.pathname); return route.abort();
      }
      return route.continue();
    });

    await page.goto(base + '/#/parametres');
    for (const label of ['Compte enregistré', 'Utilisation du forfait autorisée', 'Première inférence réussie']) {
      const status = page.getByText(label, { exact: true }).locator('..');
      await status.getByText('En attente', { exact: true }).waitFor();
    }
    assert.equal(await page.getByRole('link', { name: /réglages d’utilisation de ChatGPT/i }).first().getAttribute('href'),
      'https://chatgpt.com/settings/usage');
    accountId = testAccount;
    await page.reload();
    await page.getByText('recette@example.invalid', { exact: true }).waitFor();
    await page.getByText('Compte enregistré', { exact: true }).locator('..').getByText('Oui', { exact: true }).waitFor();
    await page.getByText('Utilisation du forfait autorisée', { exact: true }).locator('..').getByText('En attente', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Préparer l’essai sur le forfait' }).count(), 0);
    await page.screenshot({ path: join(proofs, 'compte-sans-autorisation.png'), fullPage: true });

    allowed = true;
    await page.reload();
    const genericTrial = page.getByText('Essai sur une vignette fictive avec budget local en USD', { exact: true });
    await genericTrial.click({ timeout: 5000 });
    await page.getByText('Pour les deux copies du lot, utilisez « Essai borné sur le forfait ChatGPT ».', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Charger le catalogue ChatGPT' }).click();
    await page.getByLabel('Modèle ChatGPT du lot').selectOption(model);
    await page.getByLabel('Copie fictive de mathématiques').selectOption(String(copies.math));
    await page.getByLabel('Copie fictive de Python').selectOption(String(copies.python));
    const launch = page.getByRole('button', { name: 'Préparer l’essai sur le forfait' });
    assert.equal(await launch.isDisabled(), true);
    await page.getByLabel(/J’ai vérifié dans ChatGPT/).check();
    await launch.click();
    await page.getByText('6 tentatives disponibles sur 6', { exact: true }).waitFor();
    await page.getByText('La sonde sur vignette est désactivée pendant ce lot.', { exact: true }).waitFor();
    assert.equal(await genericTrial.count(), 0);
    assert.equal(planStarts, 1);
    assert.equal(previews + simulatedJobs, 0);
    const apiBudget = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Budget local de l’API' }) });
    await apiBudget.getByText('Le lot sur forfait ChatGPT a son propre compteur. Son budget réservé est de 0 USD.').waitFor();
    assert.equal(await apiBudget.getByLabel('Nouveau plafond (USD)').isEnabled(), true);
    await page.screenshot({ path: join(proofs, 'plan-six-tentatives.png'), fullPage: true });

    await page.goto(base + '/#/copies/' + otherCopy.id + '/lecture');
    await page.getByText('L’essai est ouvert sur les deux copies fictives', { exact: false }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Vérifier la requête de l’essai' }).count(), 0);
    await page.goto(base + '/#/copies/' + copies.math + '/lecture');
    await page.getByRole('button', { name: 'Vérifier la requête de l’essai' }).click();
    await page.getByText('1 requête · 1 image(s) · 0 critère(s)', { exact: true }).waitFor();
    assert.equal(previews, 1);
    assert.equal(simulatedJobs, 0);
    await page.screenshot({ path: join(proofs, 'requete-avant-envoi.png'), fullPage: true });
    await page.getByRole('button', { name: 'Lancer la lecture sur le forfait' }).click();
    const essai = page.locator('.studio-pane').filter({ has: page.getByRole('heading', { name: 'Essai sur le forfait ChatGPT' }) });
    await essai.getByRole('status').getByText('À vérifier', { exact: true }).waitFor();
    const identifiant = essai.getByText('Envoi n° 9001', { exact: true });
    assert.equal(await identifiant.isVisible(), false);
    await essai.getByText('Détails techniques', { exact: true }).click();
    await identifiant.waitFor();
    assert.equal(simulatedJobs, 1);

    plan.used = 6; plan.remaining = 0;
    await page.goto(base + '/#/parametres');
    await page.getByText('0 tentative disponible sur 6', { exact: true }).waitFor();
    await page.getByText('Première inférence réussie', { exact: true }).locator('..').getByText('Oui', { exact: true }).waitFor();
    assert.equal((await (await page.request.get(base + '/api/v1/providers')).json()).budget.limit, '0');
    assert.deepEqual(forbidden, []);
    console.log(JSON.stringify({ plan_starts: planStarts, previews, simulated_jobs: simulatedJobs,
      out_of_scope_copy_blocked: true, real_inference_requests: 0, final_attempts_remaining: 0, proofs }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
