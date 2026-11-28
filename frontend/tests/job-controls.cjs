const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const target = new URL(process.env.ATELIER_RECETTE_URL);
const data = process.env.ATELIER_DATA;
const proofs = process.env.ATELIER_RECETTE_PROOFS;
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800 && target.port === process.env.ATELIER_PORT);
assert.ok(path.resolve(data).startsWith(os.tmpdir() + path.sep));
assert.ok(path.resolve(proofs).startsWith(os.tmpdir() + path.sep));

function localWorker(code, id) {
  return execFileSync(path.join(root, '.venv/bin/python'), ['-c', code, String(id)], {
    cwd: root, env: { ...process.env, PYTHONPATH: path.join(root, 'backend') }, encoding: 'utf8',
  }).trim();
}

(async () => {
  fs.mkdirSync(proofs, { recursive: true });
  const browser = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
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
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    async function api(route, method = 'GET', value) {
      const response = await page.request.fetch(target.origin + '/api/v1' + route, {
        method, headers: { 'X-Atelier': '1' }, data: value,
      });
      assert.ok(response.ok(), `${method} ${route} · HTTP ${response.status()} · ${await response.text()}`);
      return response.json();
    }
    const health = await api('/health');
    assert.equal(health.worker, false, 'Lancer uniquement Uvicorn pour donner la main à la recette.');
    const providers = await api('/providers');
    assert.ok(!providers.openai.configured && !providers.chatgpt.configured);
    await api('/students/import', 'POST', { csv: 'student_id;nom;prenom;classe\n001;FICTIF;Camille;Recette', year: '2026-2027' });
    const school = await api('/state');
    const assessment = await api('/assessments', 'POST', { group_id: school.groups[0].id,
      title: 'Ordre des tâches locales', date: '2026-11-22', profile: 'Première EDS mathématiques' });
    const png = path.join(data, 'page-blanche-fictive.png');
    localWorker(`
from pathlib import Path
from PIL import Image
from atelier.store import location
Image.new('RGB', (320, 480), 'white').save(Path(location()) / 'page-blanche-fictive.png')
`, 0);
    const imported = await page.request.post(`${target.origin}/api/v1/assessments/${assessment.id}/upload`, {
      headers: { 'X-Atelier': '1' }, multipart: { file: { name: path.basename(png), mimeType: 'image/png', buffer: fs.readFileSync(png) } },
    });
    assert.equal(imported.status(), 202, await imported.text());
    const importedJob = await imported.json();
    localWorker(`
import sys
from atelier.jobs import claim
from atelier.store import Store, location
from atelier.worker import process
store = Store(location())
with store.transaction(write=True) as conn:
    job = claim(conn)
assert job['id'] == int(sys.argv[1])
process(store, job)
`, importedJob.id);
    await page.goto(`${target.origin}/#/evaluations/${assessment.id}/copies`);
    await page.getByText('320 × 480 px · Portrait', { exact: true }).waitFor();
    await page.getByText('Surface sombre 0 %').waitFor();
    const bytes = fs.statSync(png).size;
    await page.getByText(`Fichier source ${bytes.toLocaleString('fr-FR')} octets`, { exact: true }).waitFor();
    await page.getByText('Blanche présumée', { exact: true }).waitFor();
    await page.screenshot({ path: path.join(proofs, 'indices-scan-chrome.png'), fullPage: true });
    const copy = await api(`/assessments/${assessment.id}/copies`, 'POST', {});
    const mathPath = `/copies/${copy.id}/checks/math`;
    const first = await api(mathPath, 'POST', { version: copy.version, left: '2+3', right: '5' });
    const second = await api(mathPath, 'POST', { version: copy.version, left: '3+3', right: '6' });
    const row = job => page.locator('tbody tr').filter({ hasText: `#${job.id} ` });
    await page.goto(target.origin + '/#/parametres/taches');
    await row(first).getByRole('button', { name: 'Pause' }).click();
    await row(first).getByText('En pause', { exact: true }).waitFor();
    await row(second).getByLabel('Priorité').fill('90');
    const updated = page.waitForResponse(response => response.url().endsWith(`/api/v1/jobs/${second.id}/control`) && response.ok());
    await row(second).getByRole('button', { name: 'Enregistrer la priorité' }).click();
    assert.equal((await (await updated).json()).priority, 90);
    await row(first).getByRole('button', { name: 'Reprendre' }).click();
    await row(first).getByText('En file', { exact: true }).waitFor();
    const claimed = localWorker(`
from atelier.jobs import claim
from atelier.store import Store, location
with Store(location()).transaction(write=True) as conn:
    print(claim(conn)['id'])
`, second.id);
    assert.equal(claimed, String(second.id));
    await row(second).getByText('En cours', { exact: true }).waitFor();
    await row(second).getByRole('button', { name: 'Pause' }).click();
    await row(second).getByText('Mise en pause', { exact: true }).waitFor();
    await row(second).getByRole('button', { name: 'Annuler' }).click();
    await row(second).getByText('Annulation en cours', { exact: true }).waitFor();
    localWorker(`
import sys
from atelier.jobs import claim
from atelier.store import Store, location, one
from atelier.worker import process
store = Store(location())
with store.transaction() as conn:
    interrupted = one(conn, 'SELECT * FROM job WHERE id=?', (int(sys.argv[1]),))
process(store, interrupted)
with store.transaction(write=True) as conn:
    next_job = claim(conn)
process(store, next_job)
`, second.id);
    await row(second).getByText('Annulé', { exact: true }).waitFor();
    await row(first).getByText('Terminé', { exact: true }).waitFor();
    const cancelled = await api(`/jobs/${second.id}`);
    const finished = await api(`/jobs/${first.id}`);
    assert.equal(cancelled.result, null);
    assert.equal(finished.result.status, 'equivalent');
    assert.equal(finished.id, first.id);
    assert.equal(outbound, 0);
    assert.deepEqual(errors, []);
    await page.screenshot({ path: path.join(proofs, 'commandes-taches-chrome.png'), fullPage: true });
    const report = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      pause_reprise_id: first.id, reprise: finished.state, prioritaire_id: second.id, priorite: cancelled.priority,
      annulation: cancelled.state, scan: { import: importedJob.id, width: 320, height: 480, blank: true }, outbound, errors };
    fs.writeFileSync(path.join(proofs, 'commandes-taches-chrome.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(report);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
