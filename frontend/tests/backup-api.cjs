const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const root = path.resolve(__dirname, '../..');
const origin = new URL(process.env.ATELIER_RECETTE_URL);
const proofs = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
const keys = path.resolve(process.env.ATELIER_BACKUP_IDENTITIES);
const targets = path.resolve(process.env.ATELIER_RESTORE_ROOT);
const data = path.resolve(process.env.ATELIER_DATA);
const archives = path.resolve(process.env.ATELIER_BACKUPS);
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
assert.ok(Number(origin.port) >= 8800);
for (const folder of [data, proofs, keys, targets, archives]) assert.ok(folder.startsWith(os.tmpdir() + path.sep));
assert.equal(new Set([data, proofs, keys, targets, archives]).size, 5);

(async () => {
  verifierBuild();
  await verifierBuildServi(origin);
  fs.mkdirSync(proofs, { recursive: true, mode: 0o700 });
  const browser = await chromium.launch({ headless: false, executablePath: '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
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
    page.setDefaultTimeout(18000);
    page.on('pageerror', error => errors.push(error.message));
    async function api(route, method = 'GET', payload) {
      const response = await page.request.fetch(origin.origin + '/api/v1' + route, {
        method, headers: { 'X-Atelier': '1' }, data: payload,
      });
      assert.ok(response.ok(), `${method} ${route} · HTTP ${response.status()} · ${await response.text()}`);
      return response.json();
    }
    const identity = 'preuve-fictive.agekey';
    const recipient = execFileSync('age-keygen', ['-y', path.join(keys, identity)], { encoding: 'utf8' }).trim();
    const health = await api('/health');
    assert.ok(health.worker);
    const providers = await api('/providers');
    assert.ok(!providers.openai.configured && !providers.chatgpt.configured);
    const demo = await api('/demo', 'POST', {});
    const assessment = await api(`/assessments/${demo.assessment_id}`);
    const finalized = assessment.copies.find(copy => copy.final_id);
    assert.ok(finalized);
    const reference = await api(`/copies/${finalized.id}`);
    await page.goto(origin.origin + '/#/parametres');
    const block = page.getByRole('heading', { name: 'Sauvegardes locales' }).locator('xpath=../..');
    async function verifierReference(id) {
      await block.getByRole('status').getByText('Terminé', { exact: true }).waitFor();
      const details = block.getByText('Détails techniques', { exact: true });
      const reference = block.getByText(`Traitement n° ${id}`, { exact: true });
      await reference.waitFor({ state: 'attached' });
      assert.equal(await reference.isVisible(), false);
      await details.click();
      await reference.waitFor();
      await details.click();
    }
    await block.getByLabel('Clé publique age', { exact: true }).fill(recipient);
    const create = page.waitForResponse(response => response.url().endsWith('/api/v1/backups') &&
      response.request().method() === 'POST');
    await block.getByRole('button', { name: 'Créer une sauvegarde chiffrée' }).click();
    const creation = await create;
    assert.equal(creation.status(), 202, await creation.text());
    const created = await creation.json();
    await verifierReference(created.id);
    const saved = await api(`/jobs/${created.id}`);
    await block.getByText('Archive présente', { exact: true }).waitFor();
    await block.getByText('Restaurer dans un dossier isolé', { exact: true }).click();
    await block.getByLabel('Nom de l’archive', { exact: true }).fill(saved.result.archive);
    await block.getByLabel('Nom de la clé de restauration sur disque').fill(identity);
    await block.getByLabel('Nom du nouveau dossier').fill('restauration-fictive');
    const restore = page.waitForResponse(response => response.url().endsWith('/api/v1/backups/restores') &&
      response.request().method() === 'POST');
    await block.getByRole('button', { name: 'Restaurer l’archive' }).click();
    const restoration = await restore;
    assert.equal(restoration.status(), 202, await restoration.text());
    const restored = await restoration.json();
    await verifierReference(restored.id);
    const result = await api(`/jobs/${restored.id}`);
    assert.equal(result.result.restoration, 'restauration-fictive');
    assert.equal(result.result.isolated, true);
    assert.deepEqual(await api(`/copies/${finalized.id}`), reference);
    const copied = execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
import json, sys
from atelier.copies import current
from atelier.store import Store
with Store(sys.argv[1]).transaction() as conn:
    print(json.dumps(current(conn, int(sys.argv[2])), ensure_ascii=False))
`, path.join(targets, result.result.restoration), String(finalized.id)], {
      cwd: root, env: { ...process.env, PYTHONPATH: path.join(root, 'backend') }, encoding: 'utf8',
    });
    assert.deepEqual(JSON.parse(copied), reference);
    assert.equal(fs.statSync(path.join(archives, saved.result.archive)).mode & 0o777, 0o600);
    assert.equal(fs.statSync(path.join(targets, result.result.restoration)).mode & 0o777, 0o700);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    await block.screenshot({ path: path.join(proofs, 'archive-et-restauration.png') });
    const report = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      archive_job: created.id, restore_job: restored.id, files: result.result.files,
      archived_copy: finalized.id, archived_snapshot: finalized.final_id, external, errors };
    fs.writeFileSync(path.join(proofs, 'archive-et-restauration.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(report);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
