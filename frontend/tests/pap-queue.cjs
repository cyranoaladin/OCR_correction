const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');

const target = new URL(process.env.ATELIER_RECETTE_URL);
const student = Number(process.env.ATELIER_RECETTE_STUDENT);
const release = process.env.ATELIER_RECETTE_PAP_RELEASE;
const source = process.env.ATELIER_RECETTE_PAP;
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800);
assert.ok(student > 0 && release?.startsWith('/tmp/atelier-pap-queue-stage.') && source?.startsWith('/tmp/atelier-pap-queue-stage.'));

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  let outside = 0;
  let submissions = 0;
  const errors = [];
  try {
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== target.origin) { outside += 1; return route.abort(); }
      if (request.method() === 'POST' && /^\/api\/v1\/(jobs|providers)/.test(url.pathname)) {
        submissions += 1;
        return route.abort();
      }
      return route.continue();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const api = async path => {
      const response = await page.request.get(target.origin + '/api/v1' + path);
      assert.ok(response.ok(), `${path}: ${response.status()}`);
      return response.json();
    };
    const openUpload = async () => {
      const trigger = page.getByText('Recevoir un document restreint', { exact: true });
      if (!await page.getByLabel('Provenance privée').isVisible()) await trigger.click();
      await page.getByLabel('Document source PDF').setInputFiles(source);
      await page.getByLabel('Provenance privée').fill('PROVENANCE-FICTIVE-PAP-FILE');
      const receipt = page.waitForResponse(response => response.url().endsWith('/pap/1/documents/prepare') &&
        response.request().method() === 'POST');
      await page.getByRole('button', { name: 'Recevoir le PDF restreint' }).click();
      const response = await receipt;
      assert.equal(response.status(), 202);
      const queued = await response.json();
      assert.ok(queued.id && !queued.document_id);
      assert.equal(queued.state, 'queued');
      return queued.id;
    };
    await page.goto(target.origin + `/#/eleves/${student}?onglet=amenagements`);
    await page.getByText('Document non fourni à l’Atelier', { exact: true }).waitFor();
    const capabilities = await api('/health');
    assert.equal(capabilities.worker, false);
    assert.equal(capabilities.local_ocr, true);
    const first = await openUpload();
    assert.deepEqual(await api('/jobs'), []);
    assert.deepEqual((await api('/state')).jobs, []);
    await page.getByText('Document en préparation locale', { exact: true }).waitFor();
    await page.reload();
    const jobs = page.locator('details').filter({ has: page.getByText('Préparations de pièces', { exact: true }) });
    await jobs.locator('summary').click();
    await jobs.getByText('En file', { exact: true }).waitFor();
    assert.equal(await page.getByRole('img', { name: /Page du document restreint/ }).count(), 0);
    await jobs.getByRole('button', { name: 'Mettre en pause' }).click();
    await jobs.getByText('En pause', { exact: true }).waitFor();
    await jobs.getByRole('button', { name: 'Reprendre' }).click();
    await jobs.getByText('En file', { exact: true }).waitFor();
    await jobs.getByRole('button', { name: 'Annuler' }).click();
    await jobs.getByText('Annulé', { exact: true }).waitFor();
    assert.equal((await api(`/pap/1/tasks/${first}`)).state, 'cancelled');
    assert.deepEqual((await api(`/pap/1/students/${student}`)).documents, []);
    const next = await openUpload();
    assert.notEqual(first, next);
    fs.writeFileSync(release, 'démarrer le worker du stage fictif\n', { flag: 'wx' });
    await page.getByRole('img', { name: 'Page 1 du document restreint' }).waitFor();
    await page.getByText('Association incertaine', { exact: true }).waitFor();
    const task = await api(`/pap/1/tasks/${next}`);
    assert.equal(task.state, 'succeeded');
    const ocrResponse = page.waitForResponse(response => response.url().endsWith('/pages/1/ocr/prepare') &&
      response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Extraire le texte de cette page avec l’OCR local' }).click();
    const queuedOcr = await ocrResponse;
    assert.equal(queuedOcr.status(), 202);
    const ocr = await queuedOcr.json();
    assert.equal(ocr.kind, 'pap_ocr');
    await page.locator('pre:visible').filter({ hasText: /Dispositions|Temps major/i }).waitFor();
    assert.ok((await api(`/pap/1/tasks/${ocr.id}`)).regions.length > 0);
    await page.reload();
    await page.getByLabel('Document à revoir').selectOption(task.document_id);
    await page.locator('pre:visible').filter({ hasText: /Dispositions|Temps major/i }).waitFor();
    assert.deepEqual(await api('/jobs'), []);
    assert.deepEqual((await api('/state')).jobs, []);
    assert.equal((await api('/providers')).budget.limit, '0');
    assert.deepEqual(errors, []);
    assert.equal(outside, 0);
    assert.equal(submissions, 0);
    console.log('Chrome PAP · 202 avant worker, reprise après rechargement, pause/reprise/annulation, PDF prêt puis OCR Tesseract retrouvé après rechargement. Zéro envoi.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
