const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const target = new URL(process.env.ATELIER_RECETTE_URL ?? 'http://127.0.0.1:8883');
const data = path.resolve(process.env.ATELIER_DATA ?? '');
const evidence = path.resolve(process.env.ATELIER_RECETTE_PROOFS ?? path.join(os.tmpdir(), 'atelier-decoupage-preuve'));
assert.equal(target.protocol, 'http:');
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800);
assert.equal(target.port, process.env.ATELIER_PORT);
assert.ok(data.startsWith(os.tmpdir() + path.sep), 'La recette exige un dossier de données isolé.');

async function json(api, method, route, value) {
  const response = await api.fetch(target.origin + '/api/v1' + route, {
    method, headers: { 'X-Atelier': '1' }, data: value,
  });
  assert.ok(response.ok(), `${method} ${route} : ${response.status()} ${await response.text()}`);
  return response.json();
}

async function groups(section) {
  const lists = await section.locator('fieldset').all();
  return Promise.all(lists.map(group => group.getByRole('link', { name: /^Page \d+$/ }).allTextContents()));
}

(async () => {
  fs.mkdirSync(evidence, { recursive: true });
  const fixture = path.join(data, 'classe-decoupage-fictive.pdf');
  execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
pdf = Canvas(sys.argv[1], pagesize=(280, 380))
for number in range(1, 7):
    pdf.setPageRotation(180 if number == 4 else 0)
    if number != 2:
        pdf.drawString(23, 200, f"Feuillet de classe fictif {number}.")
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
    assert.ok(health.worker && health.migration >= 5);
    assert.ok(!providers.chatgpt.configured && !providers.openai.configured);
    await json(page.request, 'POST', '/students/import', {
      csv: 'student_id;nom;prenom;classe\n018;FICTIVE;Recette;Découpage fictif', year: '2026-2027',
    });
    const school = await json(page.request, 'GET', '/state');
    const assessment = await json(page.request, 'POST', '/assessments', {
      group_id: school.groups[0].id, title: 'Atelier de découpage fictif', date: '2026-11-22', profile: 'Première EDS mathématiques',
    });
    const endpoint = '/assessments/' + assessment.id;
    const student = (await json(page.request, 'GET', endpoint)).roster[0];
    await json(page.request, 'PUT', endpoint + '/roster/' + student.id, { attendance: 'absent', version: student.condition_version });
    const pageUrl = target.origin + '/#/evaluations/' + assessment.id + '/copies';
    await page.goto(pageUrl);
    await page.getByLabel('Scans des copies').setInputFiles(fixture);
    const section = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Découper un PDF de classe' }) });
    await section.getByLabel('PDF à découper').waitFor({ timeout: 30000 });
    const before = await json(page.request, 'GET', endpoint);
    assert.equal(before.pages.length, 6);
    const fileId = String(before.pages[0].file_id);
    await section.getByLabel('PDF à découper').selectOption(fileId);
    await section.getByLabel('Nombre de pages par copie').fill('4');
    await section.getByRole('button', { name: 'Proposer le découpage' }).click();
    await section.getByText('Proposition enregistrée en brouillon.').waitFor();
    const perCount = await groups(section);
    assert.deepEqual(perCount.map(list => list.length), [4, 2]);
    page.once('dialog', dialog => dialog.accept());
    await section.getByRole('button', { name: 'Annuler le brouillon' }).click();
    await section.getByLabel('PDF à découper').waitFor();
    assert.equal((await json(page.request, 'GET', endpoint)).copies.length, 0);
    assert.equal(await json(page.request, 'GET', endpoint + '/assembly/draft'), null);

    await section.getByLabel('PDF à découper').selectOption(fileId);
    await section.getByLabel('Méthode de découpage').selectOption('separators');
    await section.getByRole('checkbox', { name: 'Couper après la page 2' }).check();
    await section.getByRole('checkbox', { name: 'Couper après la page 5' }).check();
    await section.getByRole('button', { name: 'Proposer le découpage' }).click();
    await section.getByText('Proposition enregistrée en brouillon.').waitFor();
    const bySeparators = await groups(section);
    assert.deepEqual(bySeparators.map(list => list.length), [2, 3, 1]);
    const row = number => section.locator('li').filter({ has: page.getByRole('link', { name: 'Page ' + number, exact: true }) });
    await row(6).dragTo(row(5), { sourcePosition: { x: 4, y: 10 }, targetPosition: { x: 4, y: 10 } });
    assert.deepEqual(await groups(section), [['Page 1', 'Page 2'], ['Page 3', 'Page 4', 'Page 6', 'Page 5']]);
    await section.getByRole('button', { name: 'Couper après la page 6' }).click();
    await section.getByRole('button', { name: 'Fusionner le groupe 1 avec le suivant' }).click();
    assert.deepEqual((await groups(section)).map(list => list.length), [5, 1]);
    await section.getByRole('button', { name: 'Couper après la page 2' }).click();
    await section.getByRole('button', { name: 'Monter la page 4' }).click();
    await section.getByLabel('Type de la page 2').selectOption('blank');
    await section.getByLabel('Type de la page 4').selectOption('continuation');
    await section.getByLabel('Type de la page 6').selectOption('annex');
    const edited = await groups(section);
    assert.deepEqual(edited, [['Page 1', 'Page 2'], ['Page 4', 'Page 3', 'Page 6'], ['Page 5']]);
    assert.ok(await section.getByRole('button', { name: 'Confirmer et créer les copies' }).isDisabled());
    await section.getByRole('button', { name: 'Enregistrer le brouillon' }).click();
    await section.getByRole('button', { name: 'Confirmer et créer les copies' }).waitFor();
    await section.getByText('Brouillon enregistré.', { exact: true }).waitFor();

    execFileSync(path.join(root, 'atelier'), ['restart', '--no-browser'], { cwd: root, env: process.env, timeout: 30000 });
    await page.reload();
    await section.getByText('Brouillon enregistré', { exact: true }).waitFor();
    assert.deepEqual(await groups(section), edited);
    await section.screenshot({ path: path.join(evidence, 'brouillon-repris.png') });

    const second = await context.newPage();
    await second.goto(pageUrl);
    const panel = second.locator('section').filter({ has: second.getByRole('heading', { name: 'Découper un PDF de classe' }) });
    await panel.getByText('Brouillon enregistré', { exact: true }).waitFor();
    await row(3).getByLabel('Numéro inscrit').fill('7');
    await section.getByRole('button', { name: 'Enregistrer le brouillon' }).click();
    await section.getByText('Brouillon enregistré.', { exact: true }).waitFor();
    await panel.getByLabel('Type de la page 3').selectOption('annex');
    await panel.getByRole('button', { name: 'Enregistrer le brouillon' }).click();
    await panel.getByText('Le brouillon a changé. Rechargez-le avant de continuer.').waitFor();
    assert.equal(await panel.getByLabel('Type de la page 3').inputValue(), 'annex');
    await second.close();
    await section.getByRole('button', { name: 'Confirmer et créer les copies' }).click();
    await section.getByText('3 copie(s) créée(s). Il reste à vérifier leur attribution et leur pagination.').waitFor();
    const after = await json(page.request, 'GET', endpoint);
    const order = after.copies.map(copy => copy.page_ids.map(id => after.pages.find(p => p.id === id).number));
    assert.deepEqual(order, [[1, 2], [4, 3, 6], [5]]);
    assert.deepEqual(after.pages.map(p => p.role), ['answer', 'blank', 'answer', 'continuation', 'answer', 'annex']);
    assert.ok(after.copies.every(copy => !copy.complete && copy.student_id === null &&
      copy.score.grade === null && copy.pagination_gaps.length === 0));
    assert.equal(after.roster[0].attendance, 'absent');
    assert.equal(after.pages.find(p => p.number === 4).source_rotation, 180);
    assert.deepEqual(after.pages.map(p => p.original_digest), before.pages.map(p => p.original_digest));
    assert.equal(await json(page.request, 'GET', endpoint + '/assembly/draft'), null);
    assert.deepEqual(errors, []);
    assert.equal(outbound, 0);
    const record = { atelier: health.version, migration: health.migration, chrome: browser.version(),
      pdf: 'PDF fictif de 6 pages, blanche présumée p. 2, orientation source 180° p. 4',
      count: perCount.map(list => list.length), separators: bySeparators.map(list => list.length),
      copies: order, page_roles: after.pages.map(p => p.role), no_score: true, absent_preserved: true,
      resumed_after_restart: true, draft_conflict_visible: true, external_requests: outbound };
    fs.writeFileSync(path.join(evidence, 'navigateur.json'), JSON.stringify(record, null, 2) + '\n');
    console.log(JSON.stringify(record, null, 2));
  } finally {
    await browser.close();
  }
})().catch(problem => { console.error(problem); process.exitCode = 1; });
