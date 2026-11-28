const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
const assessmentId = Number(process.env.ATELIER_RECETTE_ASSESSMENT);
assert.ok(target.hostname === '127.0.0.1' && Number(target.port) >= 8800 && assessmentId > 0);

(async () => {
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'],
  });
  const context = await browser.newContext();
  const providerPosts = [];
  const outside = [];
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== target.origin) { outside.push(url.hostname); return route.abort(); }
    if (request.method() === 'POST' && /\/jobs$/.test(url.pathname)) { providerPosts.push(url.pathname); return route.abort(); }
    return route.continue();
  });
  const page = await context.newPage();
  try {
    await page.goto(target.origin + '/#/evaluations/' + assessmentId + '/correction');
    const box = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Assistance par lot' }) });
    await box.getByLabel('Type d’analyse').selectOption('verify');
    await box.getByLabel('Modèle envisagé').fill('MODELE-FICTIF');
    await box.getByLabel('Montant à prévoir par copie').fill('0');
    await box.getByLabel('Question du lot', { exact: true }).selectOption('Q1');
    await box.getByLabel('Motif de la seconde analyse').selectOption('scoring_disagreement');
    await box.getByLabel('Critère à réexaminer').selectOption('C1');
    await box.getByText('Choisir les copies', { exact: false }).click();
    await box.locator('input[type=checkbox]').first().check();
    await box.getByRole('button', { name: 'Estimer le lot' }).click();
    await box.getByText('1 envoi(s) maximum', { exact: true }).waitFor();
    await box.getByRole('list', { name: 'Copies retenues' }).waitFor();
    await box.getByText('1 copie(s) exclue(s)').waitFor();
    assert.ok(await box.getByText(/aménagements v\d+/).isVisible());
    assert.ok(await box.getByRole('button', { name: 'Lancer le lot' }).isDisabled());
    await box.getByRole('button', { name: 'Fermer l’aperçu' }).click();
    assert.equal(await box.getByRole('list', { name: 'Copies retenues' }).count(), 0);
    assert.deepEqual(await (await page.request.get(target.origin + '/api/v1/jobs')).json(), []);
    assert.deepEqual(providerPosts, []);
    assert.deepEqual(outside, []);
    console.log('Chrome · aperçu groupé motif/critère, 1 retenue et 1 exclue, versions et plafond; annulation, 0 tâche et 0 appel.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
