const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.equal(target.port, '8886');
assert.ok(process.env.ATELIER_DATA?.startsWith('/tmp/atelier-api-030.'));

(async () => {
  const chrome = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  const errors = [];
  let outside = 0;
  const context = await chrome.newContext({ viewport: { width: 1410, height: 1000 } });
  await context.route('**/*', route => {
    if (new URL(route.request().url()).origin === target.origin) return route.continue();
    outside += 1; return route.abort();
  });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  const root = target.origin + '/api/v1';
  try {
    await page.goto(target.origin + '/#/parametres');
    await page.getByLabel('Clé API de projet').fill('fictive-recette-interface');
    await page.getByLabel('Projet API').fill('proj_interface_fictive');
    await page.getByRole('button', { name: 'Protéger et enregistrer la clé' }).click();
    await page.getByText('Configuration API enregistrée.', { exact: true }).waitFor();
    const campaign = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Essais avec OpenAI Responses API' }) });
    await campaign.getByRole('button', { name: 'Charger les modèles accessibles' }).click();
    await campaign.getByLabel('Modèle à essayer').selectOption('vision-recette-fictive');
    assert.equal(await campaign.getByLabel('Plafond local de l’essai (USD)').inputValue(), '5');
    await campaign.getByLabel('Montant à prévoir pour l’essai (USD)').fill('0.40');
    await campaign.getByRole('button', { name: 'Préparer l’aperçu de l’essai' }).click();
    await campaign.getByText('5 opération(s) prévue(s) · 5 tentative(s) maximum').waitFor();
    assert.equal((await (await page.request.get(root + '/providers')).json()).budget.limit, '0');
    assert.deepEqual((await (await page.request.get(root + '/providers/openai/qualification')).json()).jobs, []);
    const start = page.waitForResponse(response =>
      response.url() === root + '/providers/openai/qualification' && response.request().method() === 'POST');
    await campaign.getByRole('button', { name: 'Lancer les 5 opérations fictives' }).click();
    assert.equal((await start).status(), 202);
    await page.reload();
    await campaign.getByText('Correction structurée qualifiée', { exact: false }).waitFor();
    await campaign.getByText('Lecture d’image qualifiée', { exact: false }).waitFor();
    await campaign.getByText('Brouillons de copie qualifiés', { exact: false }).waitFor();
    const final = await (await page.request.get(root + '/providers')).json();
    const results = await (await page.request.get(root + '/providers/openai/qualification')).json();
    assert.equal(final.chatgpt.plan_trial.used, 4);
    assert.equal(final.chatgpt.plan_trial.reserved, 0);
    assert.equal(final.budget.limit, '5');
    assert.equal(final.budget.reserved, '0');
    assert.equal(final.budget.used, '0.4');
    assert.equal(results.jobs.length, 5);
    assert.ok(results.jobs.every(job => job.verified && job.attempts_sent === 1 && job.usage.total_tokens === 34));
    assert.equal(outside, 0);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ fixture_jobs: results.jobs.length, single_attempt: true, receipt_after_reload: true,
      completed_token_count_simulated: 170, estimated_usd_simulated: final.budget.used, limit_simulated: final.budget.limit,
      requests_to_network: 0, browser_external: outside, historical_attempts: final.chatgpt.plan_trial.used }));
  } finally {
    await chrome.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
