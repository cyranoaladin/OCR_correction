const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
const copyId = Number(process.env.ATELIER_RECETTE_COPY);
const trial = process.env.ATELIER_RECETTE_PLAN_TRIAL === '1';
const [firstCriterion, nextCriterion] = trial ? ['M1', 'M2'] : ['C1', 'C2'];
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800 && target.port === process.env.ATELIER_PORT);
assert.ok(copyId > 0);

(async () => {
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'],
  });
  let outside = 0;
  let providerPosts = 0;
  const errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== target.origin) { outside += 1; return route.abort(); }
      if (request.method() === 'POST' && /\/(jobs|providers)(\/|$)/.test(url.pathname)) {
        providerPosts += 1;
        return route.abort();
      }
      return route.continue();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const api = route => page.request.get(target.origin + '/api/v1' + route).then(response => response.json());
    const before = await api('/jobs');
    assert.equal(before.some(job => job.provider), false);
    const connections = await api('/providers');
    assert.equal(connections.budget.limit, '0');
    assert.equal(connections.openai.configured, false);
    assert.equal(connections.chatgpt.configured, false);
    if (trial) assert.equal(connections.chatgpt.plan_trial.remaining, 6);
    await page.goto(target.origin + `/#/copies/${copyId}/correction`);
    if (trial) await page.getByRole('heading', { name: 'Essai sur le forfait ChatGPT' }).waitFor();
    await page.getByLabel('Demander une seconde analyse').check();
    const question = page.getByLabel('Question à réexaminer');
    await question.selectOption('Q1');
    await page.getByLabel('Critère à réexaminer').selectOption(firstCriterion);
    const reason = page.getByLabel('Motif de la seconde analyse');
    const expected = ['Méthode inconnue', 'Contradiction entre le corrigé et la copie', 'Preuve insuffisante',
      'Désaccord de notation', 'Fort impact d’un doute'];
    assert.deepEqual(await reason.locator('option:not([value=""])').allTextContents(), expected);
    const prepare = page.getByRole('button', { name: 'Préparer le périmètre local' });
    assert.equal(await prepare.isDisabled(), true);
    await reason.selectOption('reference_conflict');
    await prepare.click();
    await page.getByText(`Périmètre préparé · Q1 · ${firstCriterion}`, { exact: true }).waitFor();
    await page.getByText(/Contradiction entre le corrigé et la copie · Copie v\d+.*Références v\d+/).waitFor();
    await page.getByLabel('Critère à réexaminer').selectOption(nextCriterion);
    await page.getByText(`Périmètre préparé · Q1 · ${firstCriterion}`, { exact: true }).waitFor({ state: 'hidden' });
    await prepare.click();
    await page.getByText(`Périmètre préparé · Q1 · ${nextCriterion}`, { exact: true }).waitFor();
    if (trial) {
      await page.getByText('Le lot sur forfait conserve ses deux copies imprimées. Le projet API suit sa qualification propre.').waitFor();
      assert.equal(await page.getByRole('button', { name: 'Confirmer et envoyer la seconde analyse' }).count(), 0);
    }
    assert.deepEqual(await api('/jobs'), before);
    const after = await api('/providers');
    assert.equal(after.budget.limit, '0');
    if (trial) assert.deepEqual(after.chatgpt.plan_trial, connections.chatgpt.plan_trial);
    assert.equal(outside, 0);
    assert.equal(providerPosts, 0);
    assert.deepEqual(errors, []);
    console.log(`Chrome · cinq motifs, Q1/${firstCriterion} puis Q1/${nextCriterion}, versions visibles, aucun compte actif, budget nul, zéro nouvelle tâche et zéro trafic fournisseur.${trial ? ' Compteur du lot fictif identique.' : ''}`);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
