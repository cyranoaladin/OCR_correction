const assert = require('node:assert/strict');
const { mkdirSync } = require('node:fs');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const base = new URL(process.env.ATELIER_RECETTE_URL);
const output = process.env.ATELIER_RECETTE_PROOFS;
const copyId = Number(process.env.ATELIER_RECETTE_COPY);
const assessmentId = Number(process.env.ATELIER_RECETTE_ASSESSMENT);
assert.equal(base.hostname, '127.0.0.1');
assert.ok(Number(base.port) >= 8800 && copyId && assessmentId && output);
mkdirSync(output, { recursive: true });

(async () => {
  verifierBuild();
  await verifierBuildServi(base);
  const browser = await chromium.launch({ executablePath: process.env.ATELIER_RECETTE_BROWSER });
  const context = await browser.newContext();
  let outside = 0;
  await context.route('**/*', request => {
    if (new URL(request.request().url()).origin === base.origin) return request.continue();
    outside++;
    return request.abort();
  });
  try {
    const page = await context.newPage();
    await page.goto(base + '#/copies/' + copyId + '/lecture');
    const panel = page.locator('.ai-pane');
    await panel.getByLabel('Modèle', { exact: true }).fill('modele-fictif');
    await panel.getByLabel('Montant à prévoir pour cet envoi (USD)', { exact: true }).fill('0.50');
    await panel.getByRole('button', { name: 'Prévisualiser l’envoi' }).click();
    await panel.getByText('Compte · Projet proj_fictif_un · Modèle modele-fictif', { exact: true }).waitFor();
    await panel.getByText('Images JPEG masquées', { exact: true }).waitFor();
    await page.screenshot({ path: output + '/prevol-individuel.png' });
    const switched = await page.request.put(base + 'api/v1/providers', {
      headers: { 'X-Atelier': '1' },
      data: { api_key: 'cle-fictive-deux', project: 'proj_fictif_deux' },
    });
    assert.equal(switched.status(), 200);
    await panel.getByRole('button', { name: 'Lancer la lecture' }).click();
    await panel.getByText(/Le compte sélectionné a changé depuis l’aperçu/).waitFor();
    await panel.getByRole('button', { name: 'Prévisualiser l’envoi' }).click();
    await panel.getByText('Compte · Projet proj_fictif_deux · Modèle modele-fictif', { exact: true }).waitFor();

    await page.goto(base + '#/evaluations/' + assessmentId + '/lecture');
    const batch = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Assistance par lot', exact: true }) });
    await batch.getByLabel('Modèle qualifié').selectOption('modele-fictif');
    await batch.getByLabel('Montant à prévoir par copie (USD)').fill('0.50');
    await batch.getByText('Choisir les copies', { exact: false }).click();
    await batch.getByRole('checkbox').first().check();
    await batch.getByRole('button', { name: 'Estimer le lot' }).click();
    await batch.getByText(/Compte · Projet proj_fictif_deux/).waitFor();
    const jobs = await (await page.request.get(base + 'api/v1/jobs')).json();
    assert.deepEqual(jobs, []);
    assert.equal(outside, 0);
    await page.screenshot({ path: output + '/prevol-lot.png' });
    console.log(JSON.stringify({ account_visible: true, stale_account_rejected: true, batch_account_visible: true, jobs: 0, outside }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
