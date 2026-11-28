const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const target = new URL(process.env.ATELIER_RECETTE_URL ?? 'http://127.0.0.1:8888');
const data = path.resolve(process.env.ATELIER_DATA ?? '');
const evidence = path.resolve(process.env.ATELIER_RECETTE_PROOFS ?? path.join(os.tmpdir(), 'atelier-entete-identite-preuve'));
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800);
assert.equal(target.port, process.env.ATELIER_PORT);
assert.ok(data.startsWith(os.tmpdir() + path.sep), 'La recette exige un dossier de données isolé.');

async function request(api, method, route, value) {
  return api.fetch(target.origin + '/api/v1' + route, { method, headers: { 'X-Atelier': '1' }, data: value });
}

async function json(api, method, route, value) {
  const response = await request(api, method, route, value);
  assert.ok(response.ok(), `${method} ${route} : ${response.status()} ${await response.text()}`);
  return response.json();
}

(async () => {
  fs.mkdirSync(evidence, { recursive: true });
  const fixture = path.join(data, 'copie-identites-fictives.pdf');
  execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
pdf = Canvas(sys.argv[1], pagesize=(560, 720))
pdf.setFont("Helvetica", 20)
for y, text in ((666, "Camille FICTIF - 001"), (620, "Alex BIBLIO - 002"),
                (580, "Texte de recette hors registre"), (285, "Reponse fictive sans identite.")):
    pdf.drawString(50, y, text)
pdf.showPage()
pdf.save()
`, fixture]);
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    args: ['--disable-background-networking', '--disable-component-update'],
    ...(process.env.ATELIER_RECETTE_BROWSER ? { executablePath: process.env.ATELIER_RECETTE_BROWSER } : {}),
  });
  let outbound = 0;
  const errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === target.origin) return route.continue();
      outbound += 1;
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const health = await json(page.request, 'GET', '/health');
    const providers = await json(page.request, 'GET', '/providers');
    assert.ok(health.worker && health.local_ocr && health.migration >= 5);
    assert.ok(!providers.chatgpt.configured && !providers.openai.configured);
    await json(page.request, 'POST', '/students/import', {
      csv: 'student_id;nom;prenom;classe\n001;FICTIF;Camille;Recette\n002;BIBLIO;Alex;Recette', year: '2026-2027',
    });
    const school = await json(page.request, 'GET', '/state');
    const assessment = await json(page.request, 'POST', '/assessments', {
      group_id: school.groups[0].id, title: 'Identification fictive', date: '2026-11-22', profile: 'Première EDS mathématiques',
    });
    const assessmentPath = '/assessments/' + assessment.id;
    await json(page.request, 'PUT', assessmentPath + '/rubric', {
      version: assessment.version, rubric: [{ id: 'Q1-A', question: 'Q1', label: 'Méthode', max: '1' }],
    });
    await page.goto(target.origin + '/#/evaluations/' + assessment.id + '/copies');
    await page.getByLabel('Scans des copies').setInputFiles(fixture);
    await page.getByText('Préparation terminée').waitFor({ timeout: 20000 });
    const ready = await json(page.request, 'GET', assessmentPath);
    assert.equal(ready.pages.length, 1);
    const pageId = ready.pages[0].id;
    const copy = await json(page.request, 'POST', assessmentPath + '/copies', { page_ids: [pageId] });
    const copyPath = '/copies/' + copy.id;
    await page.goto(target.origin + '/#' + copyPath + '/lecture');
    await page.getByRole('button', { name: 'Vérifier le masquage' }).click();

    // The first box follows the ordinary browser path for a hand-drawn mask.
    await page.getByRole('button', { name: 'Délimiter un masque' }).click();
    const drawing = await page.locator('.scan-drawing').boundingBox();
    assert.ok(drawing?.width && drawing?.height);
    const saveManual = page.waitForResponse(response => response.url().endsWith('/api/v1' + copyPath) &&
      response.request().method() === 'PATCH' && response.ok());
    await page.mouse.move(drawing.x + drawing.width * .68, drawing.y + drawing.height * .12);
    await page.mouse.down();
    await page.mouse.move(drawing.x + drawing.width * .85, drawing.y + drawing.height * .19, { steps: 5 });
    await page.mouse.up();
    await saveManual;
    const manual = (await json(page.request, 'GET', copyPath)).copy.masks[0].boxes[0];
    const approval = page.getByRole('checkbox', { name: 'J’ai vérifié cette page et son masquage.' });
    const approveManual = page.waitForResponse(response => response.url().endsWith('/api/v1' + copyPath) &&
      response.request().method() === 'PATCH' && response.ok());
    await approval.check();
    await approveManual;

    const queuedOCR = page.waitForResponse(response => response.request().method() === 'POST' &&
      response.url().endsWith('/identity-proposals/jobs'));
    await page.getByRole('button', { name: 'Détecter et préparer les masques' }).click();
    const queued = await queuedOCR;
    assert.equal(queued.status(), 202);
    const identityJob = (await queued.json()).id;
    await page.reload();
    await page.getByRole('button', { name: 'Vérifier le masquage' }).click();
    await page.getByText('Plusieurs identités possibles sur cette page').waitFor();
    await page.getByText('Camille FICTIF · 001', { exact: true }).waitFor();
    await page.getByText('Alex BIBLIO · 002', { exact: true }).waitFor();
    const after = (await json(page.request, 'GET', copyPath)).copy;
    assert.equal(after.student_id, null);
    assert.equal(after.regions.length, 0);
    assert.equal(after.masks[0].boxes.length, 3);
    assert.deepEqual(after.masks[0].boxes[0], manual);
    assert.equal(after.masks[0].approved, false);
    assert.equal(await approval.isChecked(), false);
    const blocked = await request(page.request, 'POST', copyPath + '/jobs/preview',
      { version: after.version, kind: 'read', provider: 'chatgpt', model: 'fictif', estimate: '0' });
    assert.equal(blocked.status(), 409);
    assert.match((await blocked.json()).detail, /masquage/);

    const maskUrl = '/api/v1' + copyPath + '/masked/' + pageId;
    const preview = page.waitForResponse(response => response.url().endsWith(maskUrl));
    await page.getByRole('button', { name: 'Aperçu du brouillon de masque' }).click();
    assert.equal((await preview).status(), 200);
    await page.getByText('Brouillon de masque à vérifier avant envoi.', { exact: true }).waitFor();
    await page.locator('img[src$="' + maskUrl + '"]').waitFor();
    await page.waitForFunction(url => {
      const image = document.querySelector('img[src$="' + url + '"]');
      return image?.complete && image.naturalWidth > 0;
    }, maskUrl);
    await page.screenshot({ path: path.join(evidence, 'masquage-identites-fictives.png') });
    const jobs = await json(page.request, 'GET', '/jobs');
    assert.deepEqual(jobs.map(job => job.kind), ['identity_detect', 'import']);
    assert.equal(jobs[0].id, identityJob);
    assert.equal(jobs[0].state, 'succeeded');
    assert.deepEqual(jobs[0].result, { added_masks: 2 });
    assert.equal(outbound, 0);
    assert.deepEqual(errors, []);
    const record = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      fixtures: 'deux identités fictives imprimées sur une copie non attribuée',
      candidates: 2, preserved_manual_masks: 1, added_masks: 2, approved: false,
      copy_unassigned: true, reopened_result: true, local_preview: 200, request_preview_blocked: blocked.status(),
      job_kinds: jobs.map(job => job.kind), external_requests: outbound };
    fs.writeFileSync(path.join(evidence, 'identites-navigateur.json'), JSON.stringify(record, null, 2) + '\n');
    console.log(JSON.stringify(record, null, 2));
  } finally {
    await browser.close();
  }
})().catch(problem => { console.error(problem); process.exitCode = 1; });
