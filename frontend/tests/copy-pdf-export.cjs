const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const origin = new URL(process.env.ATELIER_RECETTE_URL);
const data = path.resolve(process.env.ATELIER_DATA);
const proof = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
assert.equal(origin.port, '8854');
assert.ok(data.startsWith(os.tmpdir() + path.sep) && proof.startsWith(os.tmpdir() + path.sep));

(async () => {
  fs.mkdirSync(proof, { recursive: true });
  const scans = path.join(data, 'douze-scans-fictifs.pdf');
  execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
pdf=Canvas(sys.argv[1], invariant=1)
for index in range(1, 13):
    pdf.setFont('Helvetica', 20)
    pdf.drawString(70, 700, f'Atelier fictif. Feuillet {index} sur 12.')
    pdf.showPage()
pdf.save()
`, scans]);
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
      const result = await page.request.fetch(origin.origin + '/api/v1' + route, { method, data: body, headers: { 'X-Atelier': '1' } });
      assert.ok(result.ok(), `${method} ${route} · HTTP ${result.status()} · ${await result.text()}`);
      return result;
    }
    const json = async (...args) => (await api(...args)).json();
    const health = await json('/health');
    const providers = await json('/providers');
    assert.ok(health.worker && !providers.openai.configured && !providers.chatgpt.configured);
    await json('/students/import', 'POST', { csv: 'student_id;nom;prenom;classe\nF01;FICTIF;Recette;B2', year: '2026-2027' });
    const school = await json('/state');
    const assessment = await json('/assessments', 'POST', { group_id: school.groups[0].id, title: 'Export fictif 12 pages',
      date: '2026-11-22', profile: 'Première EDS mathématiques' });
    const assessmentPath = `/assessments/${assessment.id}`;
    await json(assessmentPath + '/rubric', 'PUT', { version: assessment.version, rubric: [
      { id: 'C1', question: 'Q1', label: 'Démarche fictive', max: '2' },
    ] });
    await page.goto(origin.origin + `#/evaluations/${assessment.id}/copies`);
    const upload = page.waitForResponse(response => response.url().endsWith(assessmentPath + '/upload') && response.status() === 202);
    await page.getByLabel('Scans des copies').setInputFiles(scans);
    const imported = await (await upload).json();
    let source;
    for (let i = 0; i < 240; i += 1) {
      source = await json(`/jobs/${imported.id}`);
      if (source.state === 'succeeded') break;
      assert.ok(['queued', 'running'].includes(source.state), JSON.stringify(source));
      await delay(150);
    }
    assert.equal(source.state, 'succeeded');
    const pages = source.result.page_ids;
    assert.equal(pages.length, 12);
    const copy = await json(assessmentPath + '/copies', 'POST', {
      student_id: school.students[0].id, complete: true, page_ids: pages,
    });
    const base = `/copies/${copy.id}`;
    const endpoint = base + '/exports/pdf';
    let stage = await json(base, 'PATCH', { version: copy.version, regions: [{ id: 'R1', page_id: pages[0],
      kind: 'text', question: 'Q1', text: 'Preuve fictive validée.', box: [.1, .1, .5, .12], validated: true }] });
    stage = await json(base + '/decisions', 'POST', { version: stage.copy.version, criterion_id: 'C1',
      region_id: 'R1', points: '2', motive: 'Preuve fictive établie.' });
    const snapshot = await json(base + '/finalize', 'POST', { version: stage.copy.version });
    await page.goto(origin.origin + `#${base}/validation`);

    async function exportPdf(button, legacy, reload = false) {
      const queued = page.waitForResponse(response => response.url().endsWith('/api/v1' + endpoint) &&
        response.request().method() === 'POST' && response.status() === 202);
      await button.click();
      const accepted = await queued;
      assert.ok(accepted.request().headers()['idempotency-key']);
      const job = await accepted.json();
      assert.equal(job.provider, null);
      if (reload) await page.reload();
      const [downloaded] = await Promise.all([page.waitForEvent('download'),
        page.locator(`a[href$="/exports/pdf/${job.id}/download"]`).click()]);
      const content = fs.readFileSync(await downloaded.path());
      assert.ok(content.subarray(0, 5).equals(Buffer.from('%PDF-')));
      assert.deepEqual(content, await (await api(base + legacy)).body());
      const view = await json(`${endpoint}?job_id=${job.id}`);
      assert.ok(view.result.available && view.result.pages === 12);
      const info = execFileSync('pdfinfo', [await downloaded.path()], { encoding: 'utf8' });
      assert.match(info, /^Pages:\s+13$/m);
      return { task: job.id, bytes: content.length, filename: downloaded.suggestedFilename(), sha256: view.result.sha256 };
    }

    const finalized = await exportPdf(page.getByRole('button', { name: 'Préparer le PDF annoté', exact: true }),
      '/export?mode=annotated', true);
    let live = await json(base);
    const changed = await json(base, 'PATCH', { version: live.copy.version, feedback: 'Brouillon fictif mis à jour.' });
    assert.equal(changed.copy.final_id, null);
    await page.reload();
    const provisional = await exportPdf(page.getByRole('button', { name: 'Préparer le PDF provisoire', exact: true }),
      '/export?provisional=true');
    assert.match(provisional.filename, /brouillon/);
    await page.getByText('Versions validées', { exact: true }).click();
    const historical = await exportPdf(page.getByRole('button', { name: `Préparer le dossier · version ${snapshot.id}`, exact: true }),
      `/export?mode=dossier&snapshot=${snapshot.id}`);
    assert.notEqual(historical.sha256, finalized.sha256);
    assert.equal((await page.request.get(`${origin.origin}/api/v1${endpoint}/${finalized.task}/download`)).status(), 410);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    await page.locator('[aria-label="Préparation du PDF"]').screenshot({ path: path.join(proof, 'pdf-pret.png') });
    const result = { atelier: health.version, migration: health.migration, chrome: browser.version(), pages: pages.length,
      finalized, provisional, historical, legacyEqual: true, external, errors };
    fs.writeFileSync(path.join(proof, 'copy-pdf-chrome.json'), JSON.stringify(result, null, 2) + '\n');
    console.log(result);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
