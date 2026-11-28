const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const url = new URL(process.env.ATELIER_RECETTE_URL);
const proof = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
const data = path.resolve(process.env.ATELIER_DATA);
assert.equal(url.protocol, 'http:');
assert.equal(url.hostname, '127.0.0.1');
assert.equal(url.port, '8842');
assert.ok(data.startsWith(os.tmpdir() + path.sep) && proof.startsWith(os.tmpdir() + path.sep));

(async () => {
  fs.mkdirSync(proof, { recursive: true });
  const browser = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  let external = 0;
  const errors = [];
  try {
    const context = await browser.newContext();
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === url.origin) return route.continue();
      external += 1;
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const health = await (await page.request.get(url.origin + '/api/v1/health')).json();
    const start = await (await page.request.get(url.origin + '/api/v1/providers')).json();
    assert.ok(!start.openai.configured && !start.chatgpt.configured && !start.chatgpt.plan_trial);
    assert.deepEqual([start.budget.limit, start.budget.version], ['0', 1]);
    const put = url.origin + '/api/v1/budget';
    const versions = [];
    let other;
    await page.route('**/api/v1/budget', async route => {
      if (route.request().method() !== 'PUT') return route.continue();
      versions.push(route.request().postDataJSON().version);
      if (versions.length === 1) {
        const secondTab = await page.request.put(put, { headers: { 'X-Atelier': '1' }, data: { limit: '2', version: 1 } });
        assert.equal(secondTab.status(), 200);
        other = await secondTab.json();
      }
      return route.continue();
    });
    await page.goto(url.origin + '/#/parametres');
    const section = page.getByRole('heading', { name: 'Budget local' }).locator('xpath=../..');
    const value = section.getByLabel('Nouveau plafond (USD)', { exact: true });
    const save = section.getByRole('button', { name: 'Enregistrer', exact: true });
    await value.fill('4,25');
    const stale = page.waitForResponse(response => response.url() === put && response.status() === 409);
    await save.click();
    assert.equal((await (await stale).json()).detail.current_version, 2);
    assert.equal(await value.inputValue(), '4,25');
    await section.getByText(/Le plafond local a changé/).waitFor();
    const rebase = section.getByRole('button', { name: 'Reprendre avec la version actuelle' });
    await rebase.waitFor();
    assert.ok(await save.isDisabled());
    await section.screenshot({ path: path.join(proof, 'budget-conflit.png') });
    await rebase.click();
    assert.equal(await value.inputValue(), '4,25');
    const resumed = page.waitForResponse(response => response.url() === put && response.status() === 200);
    await save.click();
    const final = await (await resumed).json();
    assert.deepEqual([final.limit, final.version], ['4.25', 3]);
    assert.deepEqual(versions, [1, 2]);
    assert.deepEqual([other.limit, other.version], ['2', 2]);
    assert.equal(final.used, '0');
    assert.equal(final.reserved, '0');
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    const record = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      browserVersions: versions, concurrentVersion: other.version, finalVersion: final.version, external, errors };
    fs.writeFileSync(path.join(proof, 'budget-chrome.json'), JSON.stringify(record, null, 2) + '\n');
    console.log(record);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
