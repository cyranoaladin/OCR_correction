const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const origin = new URL(process.env.ATELIER_RECETTE_URL);
const proof = path.resolve(process.env.ATELIER_RECETTE_PROOFS);
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
assert.equal(origin.port, '8864');
assert.ok(proof.startsWith('/tmp/atelier-030-20261123/'));

(async () => {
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
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin.origin + '/#/imports');
    await page.getByRole('link', { name: 'Mathématiques fictives', exact: true }).click();
    const list = page.getByLabel('Liste remise par le préparateur');
    const selectedStatus = page.locator('section').filter({
      has: page.getByRole('heading', { name: 'Importer les élèves', exact: true }),
    });
    const show = page.getByRole('button', { name: 'Afficher l’aperçu' });
    const confirm = page.getByRole('button', { name: 'Valider l’import' });
    await selectedStatus.getByText('Déposée', { exact: true }).waitFor();
    assert.equal(await list.inputValue(), 'liste-a');
    assert.equal(await page.getByLabel('Contenu CSV').count(), 0);
    await show.click();
    await page.getByRole('cell', { name: '001', exact: true }).waitFor();
    await selectedStatus.getByText('Analysée', { exact: true }).waitFor();
    assert.ok(await confirm.isDisabled());
    await page.getByLabel('Les identifiants appartiennent au même domaine').check();
    await show.click();
    await confirm.click();
    await page.getByText('Élèves enregistrés.', { exact: true }).waitFor();
    await selectedStatus.getByText('Importée', { exact: true }).waitFor();
    await list.selectOption('liste-b');
    await page.getByLabel('Les identifiants appartiennent au même domaine').check();
    await show.click();
    await page.getByRole('cell', { name: '001', exact: true }).waitFor();
    await page.getByText('rattacher', { exact: false }).first().waitFor();
    await page.screenshot({ path: path.join(proof, 'liste-fictive-apercu.png'), fullPage: true });
    await confirm.click();
    await page.getByText('Élèves enregistrés.', { exact: true }).waitFor();
    await page.reload();
    await list.selectOption('liste-b');
    await selectedStatus.getByText('Importée', { exact: true }).waitFor();
    await show.click();
    await page.getByText(/Cette version est déjà importée/).waitFor();
    assert.ok(await confirm.isDisabled());
    await list.selectOption('liste-c');
    await show.click();
    await page.getByRole('button', { name: 'Confirmer ensemble les nouveaux élèves sans homonyme' }).click();
    assert.equal(await page.getByLabel('Décision ligne 2').inputValue(), '');
    assert.equal(await page.getByLabel('Décision ligne 3').inputValue(), '');
    await page.getByLabel('Décision ligne 2').selectOption('0');
    await page.getByLabel('Décision ligne 3').selectOption('-1');
    await show.click();
    await confirm.click();
    await selectedStatus.getByText('À compléter', { exact: true }).waitFor();
    await page.reload();
    await list.selectOption('liste-c');
    await selectedStatus.getByText('À compléter', { exact: true }).waitFor();
    assert.ok(await page.getByLabel('Encodage du fichier').isDisabled());
    await show.click();
    await page.getByRole('button', { name: 'Accéder aux lignes différées' }).click();
    await page.getByText('déjà importée', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Décision ligne 2').count(), 0);
    await page.getByLabel('Décision ligne 3').selectOption('0');
    await show.click();
    await confirm.click();
    await selectedStatus.getByText('Importée', { exact: true }).waitFor();
    const [state, health] = await Promise.all(['/state?workspace=1', '/health'].map(async endpoint => {
      const response = await page.request.get(origin.origin + '/api/v1' + endpoint);
      assert.ok(response.ok());
      return response.json();
    }));
    assert.equal(state.students.length, 5);
    const shared = state.students.find(student => student.student_id === '001');
    assert.equal(shared.groups.split(',').length, 2);
    assert.equal(external, 0);
    assert.deepEqual(errors, []);
    const result = { health, chrome: browser.version(), verified: [
      'liste déposée puis analysée et importée', 'position de ligne et deux homonymes avec zéros initiaux',
      'validation indisponible avant décision', 'identité réutilisée dans deux groupes',
      'lien direct, rechargement, reçu et protection contre le rejeu',
      'liste sans identifiant, import partiel et continuation sur la seule ligne différée',
    ], external, errors };
    fs.writeFileSync(path.join(proof, 'listes-chrome.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result));
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
