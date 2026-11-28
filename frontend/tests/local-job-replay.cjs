const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
const data = path.resolve(process.env.ATELIER_DATA);
const proof = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.equal(target.port, '8841');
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
      if (new URL(route.request().url()).origin === target.origin) return route.continue();
      external += 1;
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    async function api(route, method = 'GET', body) {
      const response = await page.request.fetch(target.origin + '/api/v1' + route, { method,
        headers: { 'X-Atelier': '1' }, data: body });
      assert.ok(response.ok(), `${method} ${route} · ${response.status()} ${await response.text()}`);
      return response.json();
    }
    const health = await api('/health');
    assert.ok(health.worker);
    const configured = await api('/providers');
    assert.ok(!configured.openai.configured && !configured.chatgpt.configured);
    const demo = await api('/demo', 'POST', {});
    const assessment = await api(`/assessments/${demo.assessment_id}`);
    const copy = assessment.copies[0];
    const view = await api(`/copies/${copy.id}`);
    const routePath = `/api/v1/pages/${view.pages[0].id}/variants`;
    const submitted = [];
    await page.route('**' + routePath, async route => {
      if (route.request().method() !== 'POST') return route.continue();
      const response = await route.fetch();
      assert.equal(response.status(), 202);
      submitted.push({ key: route.request().headers()['idempotency-key'], id: (await response.json()).id });
      if (submitted.length === 1) return route.abort('failed');
      return route.fulfill({ response });
    });
    await page.goto(target.origin + `#/copies/${copy.id}/lecture`);
    await page.getByText('Aperçus d’image ajustés').click();
    await page.getByLabel('Rotation de l’aperçu').selectOption('90');
    const prepare = page.getByRole('button', { name: 'Préparer l’aperçu ajusté' });
    await prepare.click();
    await page.getByText('Le serveur local est inaccessible', { exact: false }).waitFor();
    assert.equal(submitted.length, 1);
    let initial;
    for (let attempt = 0; attempt < 80; attempt += 1) {
      initial = await api(`/jobs/${submitted[0].id}`);
      if (initial.state === 'succeeded') break;
      assert.ok(['queued', 'running'].includes(initial.state), JSON.stringify(initial));
      await delay(150);
    }
    assert.equal(initial.state, 'succeeded');
    await prepare.click();
    await page.getByText('Aperçu prêt', { exact: true }).waitFor({ timeout: 15000 });
    assert.equal(submitted.length, 2);
    assert.ok(submitted[0].key);
    assert.deepEqual(submitted[1], submitted[0]);
    const jobs = await api('/jobs');
    assert.deepEqual(jobs.filter(job => job.kind === 'image_variant').map(job => job.id), [initial.id]);
    assert.equal((await api(routePath.slice('/api/v1'.length))).length, 1);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    const result = { atelier: health.version, schema: health.migration, chrome: browser.version(),
      prefixes: [routePath], request_count: 2, stable_key: true, job_id: initial.id, variants: 1, external, errors };
    fs.writeFileSync(path.join(proof, 'replay-chrome.json'), JSON.stringify(result, null, 2) + '\n');
    console.log(result);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
