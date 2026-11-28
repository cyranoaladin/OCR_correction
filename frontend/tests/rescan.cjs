const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const origin = new URL(process.env.ATELIER_RECETTE_URL).origin;
const target = new URL(origin);
const data = process.env.ATELIER_DATA;
const proofs = process.env.ATELIER_RECETTE_PROOFS;
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800 && target.port === process.env.ATELIER_PORT);
assert.ok(path.resolve(data).startsWith(os.tmpdir() + path.sep));
assert.ok(path.resolve(proofs).startsWith(os.tmpdir() + path.sep));

async function call(browserRequest, route, method = 'GET', data) {
  const response = await browserRequest.fetch(origin + '/api/v1' + route, { method, headers: { 'X-Atelier': '1' }, data });
  assert.ok(response.ok(), `${method} ${route} · HTTP ${response.status()} · ${await response.text()}`);
  return response;
}

async function upload(page, assessment, source) {
  await page.goto(`${origin}/#/evaluations/${assessment}/copies`);
  const uploaded = page.waitForResponse(response => response.url().endsWith(`/api/v1/assessments/${assessment}/upload`) &&
    response.request().method() === 'POST' && response.ok());
  await page.getByLabel('Scans des copies').setInputFiles(source);
  const job = await (await uploaded).json();
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const ready = await (await call(page.request, '/jobs/' + job.id)).json();
    if (ready.state === 'succeeded') return ready;
    assert.ok(['queued', 'running'].includes(ready.state), JSON.stringify(ready));
    await delay(160);
  }
  throw new Error(`Import ${job.id} encore en cours après 30 secondes`);
}

(async () => {
  fs.mkdirSync(proofs, { recursive: true });
  const initialPath = path.join(data, 'Initial-fictif.pdf');
  const replacementPath = path.join(data, 'Nouveau-fictif.pdf');
  execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
for filename, labels in ((sys.argv[1], ('Q1. Scan initial. Coin plie.', 'Q2. Conclusion intacte.')), (sys.argv[2], ('Q1. Nouveau scan complet.',))):
    pdf = Canvas(filename)
    for label in labels:
        pdf.setFont('Helvetica', 28)
        pdf.drawString(72, 718, label)
        pdf.showPage()
    pdf.save()
`, initialPath, replacementPath]);
  const browser = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  let outbound = 0;
  const errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      outbound += 1;
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const json = async (...args) => (await call(page.request, ...args)).json();
    const health = await json('/health');
    assert.ok(health.worker);
    const providers = await json('/providers');
    assert.ok(!providers.openai.configured && !providers.chatgpt.configured);
    await json('/students/import', 'POST', { csv: 'student_id;nom;prenom;classe\n001;FICTIF;Camille;Recette', year: '2026-2027' });
    const school = await json('/state');
    const assessment = await json('/assessments', 'POST', { group_id: school.groups[0].id,
      title: 'Remplacement fictif du scan', date: '2026-11-22', profile: 'Première EDS mathématiques' });
    const assessmentUrl = `/assessments/${assessment.id}`;
    await json(assessmentUrl + '/rubric', 'PUT', { version: assessment.version, rubric: [
      { id: 'A', question: 'Q1', label: 'Méthode', max: '1' }, { id: 'B', question: 'Q2', label: 'Conclusion', max: '1' },
    ] });
    const oldImport = await upload(page, assessment.id, initialPath);
    const [oldPage, neighbor] = oldImport.result.page_ids;
    const copy = await json(assessmentUrl + '/copies', 'POST', { student_id: school.students[0].id,
      page_ids: [oldPage, neighbor], complete: true });
    const copyUrl = `/copies/${copy.id}`;
    let view = await json(copyUrl, 'PATCH', { version: copy.version, regions: [
      { id: 'old-claim', page_id: oldPage, question: 'Q1', kind: 'text', text: 'Preuve à revoir', box: [0.05, .08, .8, .20], validated: true },
      { id: 'neighborhood', page_id: neighbor, question: 'Q2', kind: 'text', text: 'Preuve conservée', box: [.05, .08, .8, .2], validated: true },
    ] });
    for (const [criterion_id, region_id] of [['A', 'old-claim'], ['B', 'neighborhood']]) {
      view = await json(copyUrl + '/decisions', 'POST', { version: view.copy.version, criterion_id, region_id, points: '1', motive: 'Vérification fictive' });
    }
    const snapshot = await json(copyUrl + '/finalize', 'POST', { version: view.copy.version });
    const original = await (await call(page.request, `/pages/${oldPage}/image`)).body();
    const neighboringImage = await (await call(page.request, `/pages/${neighbor}/image`)).body();
    const studioUrl = origin + '/#' + copyUrl + '/lecture';
    await page.goto(studioUrl);
    await page.getByText('Nouveau scan de la page', { exact: true }).click();
    await page.getByLabel('Motif du nouveau scan').fill('Coin plié dans le premier scan');
    await page.getByRole('button', { name: 'Demander un nouveau scan' }).click();
    await page.getByText('Demande ouverte', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Rechercher les scans candidats' }).click();
    await page.getByText('Aucune nouvelle page disponible', { exact: false }).waitFor();
    await page.screenshot({ path: path.join(proofs, 'rescan-demande-ouverte.png'), fullPage: true });
    const rescan = await upload(page, assessment.id, replacementPath);
    const [replacement] = rescan.result.page_ids;
    await page.goto(studioUrl);
    await page.getByText('Nouveau scan de la page', { exact: true }).click();
    await page.getByRole('button', { name: 'Rechercher les scans candidats' }).click();
    await page.getByLabel('Nouveau scan à vérifier').selectOption(String(replacement));
    const [preview] = await Promise.all([context.waitForEvent('page'), page.getByText('Ouvrir l’image du nouveau scan').click()]);
    await preview.waitForLoadState();
    assert.equal(preview.url(), `${origin}/api/v1/pages/${replacement}/image`);
    await preview.close();
    await page.getByLabel('Motif du remplacement').fill('Numéro et contenu relus');
    await page.getByRole('button', { name: 'Confirmer le remplacement' }).click();
    await page.getByText('Demande résolue', { exact: true }).waitFor();
    assert.equal(await page.getByText('Ouvrir l’ancien scan').getAttribute('href'), `/api/v1/pages/${oldPage}/image`);
    assert.equal(await page.getByText('Ouvrir le scan de remplacement').getAttribute('href'), `/api/v1/pages/${replacement}/image`);
    await page.screenshot({ path: path.join(proofs, 'rescan-demande-resolue.png'), fullPage: true });
    const closed = await json(copyUrl);
    assert.deepEqual(closed.copy.page_ids, [replacement, neighbor]);
    assert.equal(closed.copy.rescan_requests[0].resolution.import_job_id, rescan.id);
    assert.equal(closed.copy.decisions.A.status, 'a_revoir');
    assert.equal(closed.copy.decisions.B.status, 'evalue');
    assert.deepEqual((await (await call(page.request, `/pages/${oldPage}/image`)).body()), original);
    assert.deepEqual((await (await call(page.request, `/pages/${neighbor}/image`)).body()), neighboringImage);
    const revision = await json(copyUrl + '/history/' + closed.copy.rescan_requests[0].version);
    assert.deepEqual(revision.data.pages.map(item => item.id), [oldPage, neighbor]);
    await page.goto(origin + '/#' + copyUrl + '/validation');
    await page.getByText('Versions validées', { exact: true }).click();
    const queuedPdf = page.waitForResponse(response => response.url().endsWith('/exports/pdf') &&
      response.request().method() === 'POST' && response.status() === 202);
    await page.getByRole('button', { name: `Préparer le PDF annoté · version ${snapshot.id}`, exact: true }).click();
    const pdfJob = await (await queuedPdf).json();
    const [download] = await Promise.all([page.waitForEvent('download'),
      page.locator(`a[href$="/exports/pdf/${pdfJob.id}/download"]`).click()]);
    assert.equal(download.suggestedFilename(), `copie-${copy.id}-${snapshot.id}.pdf`);
    assert.ok(fs.readFileSync(await download.path()).subarray(0, 4).equals(Buffer.from('%PDF')));
    assert.equal(outbound, 0);
    assert.deepEqual(errors, []);
    const result = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      copy_id: copy.id, snapshot: snapshot.id, old_page: oldPage, neighbor, replacement_page: replacement,
      replacement_import: rescan.id, request_version: revision.version, resolution_version: closed.copy.version,
      decisions: { old: closed.copy.decisions.A.status, neighbor: closed.copy.decisions.B.status }, outbound, errors };
    fs.writeFileSync(path.join(proofs, 'chrome-rescan.json'), JSON.stringify(result, null, 2) + '\n');
    console.log(result);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
