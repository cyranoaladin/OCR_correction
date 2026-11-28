const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const target = new URL(process.env.ATELIER_RECETTE_URL ?? 'http://127.0.0.1:8885');
const data = path.resolve(process.env.ATELIER_DATA ?? '');
const evidence = path.resolve(process.env.ATELIER_RECETTE_PROOFS ?? path.join(os.tmpdir(), 'atelier-progression-preuve'));
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800);
assert.equal(target.port, process.env.ATELIER_PORT);
assert.ok(data.startsWith(os.tmpdir() + path.sep), 'La recette exige un dossier de données isolé.');

async function request(api, method, route, value) {
  const response = await api.fetch(target.origin + '/api/v1' + route, {
    method, headers: { 'X-Atelier': '1' }, data: value,
  });
  assert.ok(response.ok(), `${method} ${route} : ${response.status()} ${await response.text()}`);
  return response.json();
}

(async () => {
  fs.mkdirSync(evidence, { recursive: true });
  const fixture = path.join(data, 'progression-fictive.pdf');
  execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
pdf = Canvas(sys.argv[1])
for page in range(48):
    for line in range(18):
        pdf.drawString(40, 760 - 24 * line, f"Progression de recette fictive, page {page+1}, ligne {line+1}.")
    pdf.showPage()
pdf.save()
`, fixture]);
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    args: ['--disable-background-networking', '--disable-component-update'],
    ...(process.env.ATELIER_RECETTE_BROWSER ? { executablePath: process.env.ATELIER_RECETTE_BROWSER } : {}),
  });
  let outbound = 0;
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === target.origin) return route.continue();
      outbound += 1;
      return route.abort();
    });
    const page = await context.newPage();
    const health = await request(page.request, 'GET', '/health');
    const providers = await request(page.request, 'GET', '/providers');
    assert.ok(health.worker && health.migration >= 5 && health.import_limits.dpi === 300);
    assert.ok(!providers.chatgpt.configured && !providers.openai.configured);
    assert.equal((await request(page.request, 'GET', '/jobs')).length, 0);
    await request(page.request, 'POST', '/students/import', {
      csv: 'student_id;nom;prenom;classe\n019;FICTIF;Progression;Classe fictive', year: '2026-2027',
    });
    const school = await request(page.request, 'GET', '/state');
    const assessment = await request(page.request, 'POST', '/assessments', {
      group_id: school.groups[0].id, title: 'Préparation progressive fictive', date: '2026-11-22', profile: 'Première EDS mathématiques',
    });
    const assessmentPath = '/assessments/' + assessment.id;
    await page.goto(target.origin + '/#/evaluations/' + assessment.id + '/copies');
    const upload = page.waitForResponse(response => response.url().endsWith(assessmentPath + '/upload') && response.status() === 202);
    await page.getByLabel('Scans des copies').setInputFiles(fixture);
    const job = await (await upload).json();
    const jobPath = '/jobs/' + job.id;
    await page.goto(target.origin + '/#/parametres/taches');
    const row = page.getByRole('row').filter({ hasText: 'Préparation des fichiers' });
    const counter = row.getByText(/^[1-9]\d* \/ 48 page\(s\) préparée\(s\)$/);
    const prepared = Number((await counter.innerText()).split(' / ')[0]);
    assert.ok(prepared > 0 && prepared < 48);
    assert.equal((await request(page.request, 'GET', assessmentPath)).pages.length, 0);
    await row.getByRole('button', { name: 'Pause', exact: true }).click();
    await row.getByText('En pause', { exact: true }).waitFor();
    await row.getByText('La reprise repart du fichier source.').waitFor();
    const paused = await request(page.request, 'GET', jobPath);
    assert.ok(paused.result.preparation.pages >= prepared && paused.result.preparation.total === 48);
    assert.equal((await request(page.request, 'GET', assessmentPath)).pages.length, 0);
    await row.screenshot({ path: path.join(evidence, 'pause-import.png') });
    await row.getByRole('button', { name: 'Reprendre' }).click();
    await row.getByText('Terminé', { exact: true }).waitFor({ timeout: 30000 });
    const finished = await request(page.request, 'GET', jobPath);
    const final = await request(page.request, 'GET', assessmentPath);
    assert.equal(finished.attempt, 2);
    assert.equal(final.pages.length, 48);
    assert.equal(new Set(finished.result.page_ids).size, 48);
    assert.deepEqual(finished.events.map(event => event.state), ['queued', 'running', 'paused', 'queued', 'running', 'succeeded']);
    assert.equal(outbound, 0);
    const record = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      dpi: health.import_limits.dpi, prepared_during_render: prepared, total: 48,
      published_before_resume: 0, published_after_resume: final.pages.length,
      attempt: finished.attempt, events: finished.events.map(event => event.state), external_requests: outbound };
    fs.writeFileSync(path.join(evidence, 'progression-navigateur.json'), JSON.stringify(record, null, 2) + '\n');
    console.log(JSON.stringify(record, null, 2));
  } finally {
    await browser.close();
  }
})().catch(problem => { console.error(problem); process.exitCode = 1; });
