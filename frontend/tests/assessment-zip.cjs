const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const origin = new URL(process.env.ATELIER_RECETTE_URL);
const data = path.resolve(process.env.ATELIER_DATA);
const proof = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
assert.equal(origin.port, '8850');
assert.ok(data.startsWith(os.tmpdir() + path.sep) && proof.startsWith(os.tmpdir() + path.sep));

(async () => {
  fs.mkdirSync(proof, { recursive: true });
  const browser = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    downloadsPath: path.join(data, 'essais-chrome'), args: ['--disable-background-networking', '--disable-component-update'] });
  let external = 0;
  const errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin.origin) return route.continue();
      external += 1;
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    async function api(route, method = 'GET', body) {
      const response = await page.request.fetch(origin.origin + '/api/v1' + route, { method, data: body,
        headers: { 'X-Atelier': '1' } });
      assert.ok(response.ok(), `${method} ${route} · HTTP ${response.status()} · ${await response.text()}`);
      return response;
    }
    const health = await (await api('/health')).json();
    assert.ok(health.worker);
    const providers = await (await api('/providers')).json();
    assert.ok(!providers.openai.configured && !providers.chatgpt.configured);
    const data = await (await api('/demo', 'POST', {})).json();
    const assessment = data.assessment_id;
    const url = `/assessments/${assessment}/exports/zip`;
    await page.goto(origin.origin + `#/evaluations/${assessment}/exports`);
    const block = page.getByRole('heading', { name: 'Télécharger les résultats' }).locator('xpath=../..');
    await block.getByLabel('Séparateur CSV').selectOption('\t');
    await block.getByLabel('Séparateur décimal').selectOption('.');
    const submission = page.waitForResponse(response => response.url().endsWith('/api/v1' + url)
      && response.request().method() === 'POST' && response.status() === 202);
    await block.getByRole('button', { name: 'Préparer les copies PDF (ZIP)' }).click();
    const accepted = await submission;
    const job = await accepted.json();
    assert.ok(accepted.request().headers()['idempotency-key']);
    assert.equal(job.provider, null);
    await page.reload();
    await block.getByText('ZIP prêt', { exact: true }).waitFor({ timeout: 30000 });
    const current = await (await api(url)).json();
    assert.equal(current.id, job.id);
    assert.ok(current.result.available && current.result.copies);
    const [download] = await Promise.all([page.waitForEvent('download'),
      block.getByRole('link', { name: 'Télécharger le ZIP', exact: true }).click()]);
    assert.equal(download.suggestedFilename(), `copies-${assessment}.zip`);
    const bytes = fs.readFileSync(await download.path());
    const legacy = await (await api(`/assessments/${assessment}/export?` + new URLSearchParams({
      format: 'zip', separator: '\t', decimal: '.',
    }))).body();
    assert.deepEqual(bytes, legacy);
    const digest = crypto.createHash('sha256').update(bytes).digest('hex');
    assert.equal(digest, current.result.sha256);
    const jobs = await (await api('/jobs')).json();
    assert.equal(jobs.filter(entry => entry.kind === 'assessment_zip').length, 1);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    await block.screenshot({ path: path.join(proof, 'zip-pret.png') });
    const record = { atelier: health.version, migration: health.migration, chrome: browser.version(), task: job.id,
      copies: current.result.copies, zipBytes: bytes.length, sha256: digest, legacyEqual: true, external, errors };
    fs.writeFileSync(path.join(proof, 'zip-chrome.json'), JSON.stringify(record, null, 2) + '\n');
    console.log(record);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
