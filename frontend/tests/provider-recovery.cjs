const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = new URL(process.env.ATELIER_RECETTE_URL);
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
assert.equal(origin.port, '8877');
assert.ok(process.env.ATELIER_DATA?.startsWith('/tmp/atelier-'));

(async () => {
  const chrome = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: false,
    args: ['--disable-background-networking', '--disable-component-update'] });
  const errors = [];
  let external = 0;
  const context = await chrome.newContext({ viewport: { width: 1400, height: 1000 } });
  await context.route('**/*', request => {
    if (new URL(request.request().url()).origin === origin.origin) return request.continue();
    external += 1;
    return request.abort();
  });
  try {
    const main = await context.newPage();
    const other = await context.newPage();
    const route = origin.origin + '/#/parametres';
    for (const page of [main, other]) {
      page.on('pageerror', issue => errors.push(issue.message));
      await page.goto(route);
      await page.getByRole('heading', { name: 'Connexions à l’IA' }).waitFor();
    }
    const endpoint = origin.origin + '/api/v1/providers';
    const state = () => main.request.get(endpoint).then(result => result.json());
    const initial = await state();
    assert.equal(initial.openai.configured, false);
    assert.equal(initial.budget.limit, '0');
    await other.getByLabel('Clé API de projet').fill('jeton-fictif-second');
    await other.getByLabel('Projet API').fill('projet_fictif_second');
    await main.getByLabel('Clé API de projet').fill('jeton-fictif-premier');
    await main.getByLabel('Projet API').fill('projet_fictif_premier');
    const first = main.waitForResponse(response => response.url() === endpoint && response.request().method() === 'PUT');
    await main.getByRole('button', { name: 'Protéger et enregistrer la clé' }).click();
    assert.equal((await first).status(), 200);
    const rebase = other.getByRole('button', { name: 'Reprendre avec la version actuelle' }).first();
    const submit = other.getByRole('button', { name: 'Protéger et enregistrer la clé' });
    const conflict = other.waitForResponse(response => response.url() === endpoint &&
      response.request().method() === 'PUT' && response.status() === 409);
    const check = await Promise.race([
      rebase.waitFor().then(() => 'stale'),
      Promise.all([submit.click({ timeout: 3500 }), conflict]).then(() => '409').catch(() => 'stale'),
    ]);
    await rebase.waitFor();
    assert.equal(await submit.isEnabled(), false);
    assert.equal(await other.getByLabel('Projet API').inputValue(), 'projet_fictif_second');
    assert.equal((await state()).openai.project, 'projet_fictif_premier');

    const started = main.waitForResponse(response => response.url() === endpoint + '/chatgpt/signin'
      && response.request().method() === 'POST');
    await main.getByRole('button', { name: 'Ouvrir la connexion ChatGPT' }).click();
    assert.equal((await started).status(), 200);
    await main.reload();
    const resumed = main.waitForResponse(response => response.url() === endpoint + '/chatgpt/signin/reprise');
    await main.getByRole('button', { name: 'Retrouver le lien de connexion' }).click();
    assert.equal((await resumed).status(), 200);
    const login = main.getByRole('link', { name: 'Ouvrir la connexion officielle' });
    await login.waitFor();
    assert.equal(new URL(await login.getAttribute('href')).origin, 'https://auth.openai.com');
    const final = await state();
    assert.equal(final.budget.limit, '0');
    assert.equal(final.chatgpt.configured, false);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ first: 200, concurrent: check, lostDraftPreserved: true, oauthReload: 200,
      noExchange: true, external, budget: final.budget.limit }));
  } finally {
    await chrome.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
