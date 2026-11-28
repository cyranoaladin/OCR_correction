const assert = require('node:assert/strict');
const path = require('node:path');
const { createRequire } = require('node:module');

async function verifierReprise(browser, origine) {
  const contexte = await browser.newContext();
  const contexteRepris = async () => browser.newContext({ storageState: await contexte.storageState() });
  let reprise, relecture;
  try {
    const page = await contexte.newPage();
    const debut = new Date('2026-11-27T15:00:00Z');
    await page.clock.install({ time: debut });
    await page.clock.pauseAt(new Date(debut.getTime() + 1000));
    page.setDefaultTimeout(2500);
    assert.equal((await page.goto(`${origine}/?etat=a_noter`)).status(), 200);
    await page.locator('a[href^="/copie/D01"]').first().click();
    await page.waitForURL('**/copie/D01?etat=a_noter');
    await page.locator('[data-page-select]').selectOption('2');
    await page.locator('[data-zoom-select]').selectOption('150');

    const points = page.locator('input[name="points_1.1"]');
    await points.press('1');
    assert.equal(await points.inputValue(), '1');
    assert.match(await page.locator('[data-brouillon-etat]').innerText(), /non enregistrée/i);
    const avant = page.url();
    const dialogue = page.waitForEvent('dialog');
    const quitter = page.locator('[data-retour-file]').click({ noWaitAfter: true });
    const dialog = await dialogue;
    assert.equal(dialog.type(), 'beforeunload');
    await dialog.dismiss();
    await quitter;
    assert.equal(page.url(), avant);
    assert.equal(await points.inputValue(), '1');

    const stocke = await page.evaluate(() => Object.entries(localStorage)
      .filter(([cle]) => cle.startsWith('circuit:reprise:v1:')));
    assert.equal(stocke.length, 1);
    assert.match(stocke[0][0], /^circuit:reprise:v1:[0-9a-f]{64}$/);
    const donnees = JSON.parse(stocke[0][1]);
    assert.equal(donnees.copie, 'D01');
    assert.equal(donnees.file, 'a_noter');
    assert.deepEqual(Object.keys(donnees).sort(), ['copie', 'file', 'reperes']);
    assert.deepEqual(Object.keys(donnees.reperes), ['D01']);
    const { page: reperePage, zoom, question, ...autres } = donnees.reperes.D01;
    assert.equal(reperePage, '2');
    assert.equal(zoom, '150');
    assert.ok(question === undefined || question === '1.1');
    assert.deepEqual(autres, {});

    reprise = await contexteRepris();
    const nouveau = await reprise.newPage();
    await nouveau.clock.install({ time: debut });
    await nouveau.clock.pauseAt(new Date(debut.getTime() + 1000));
    nouveau.setDefaultTimeout(2500);
    await nouveau.goto(`${origine}/`);
    await nouveau.waitForURL('**/?etat=a_noter');
    await nouveau.locator('[data-reprendre-copie]').click();
    await nouveau.waitForURL('**/copie/D01?etat=a_noter');
    assert.equal(await nouveau.locator('[data-page-select]').inputValue(), '2');
    assert.equal(await nouveau.locator('[data-zoom-select]').inputValue(), '150');
    assert.equal(await nouveau.locator('input[name="points_1.1"]').inputValue(), '');

    const commentaire = 'Témoin fictif conservé côté professeur.';
    await nouveau.locator('input[name="points_1.1"]').fill('1,25');
    await nouveau.locator('textarea[name="commentaire_1.1"]').fill(commentaire);
    assert.match(await nouveau.locator('[data-brouillon-etat]').innerText(), /non enregistrée/i);
    await nouveau.clock.fastForward(2000);
    await nouveau.getByText(/Brouillon enregistré à \d{2} h \d{2}/).waitFor();
    const stockage = await reprise.storageState();
    const etatWeb = stockage.origins.find(entree => entree.origin === origine);
    assert.ok(etatWeb.localStorage.every(({ value }) => !value.includes(commentaire) && !value.includes('1,25')));

    relecture = await browser.newContext({ storageState: stockage });
    const dernier = await relecture.newPage();
    dernier.setDefaultTimeout(2500);
    await dernier.goto(`${origine}/`);
    await dernier.waitForURL('**/?etat=a_noter');
    await dernier.locator('[data-reprendre-copie]').click();
    await dernier.waitForURL('**/copie/D01?etat=a_noter');
    assert.match(await dernier.locator('[data-brouillon-etat]').innerText(), /brouillon enregistré/i);
    assert.equal(await dernier.locator('input[name="points_1.1"]').inputValue(), '1,25');
    assert.equal(await dernier.locator('textarea[name="commentaire_1.1"]').inputValue(), commentaire);
  } finally {
    await relecture?.close();
    await reprise?.close();
    await contexte.close();
  }
}

module.exports = { verifierReprise };

if (require.main === module) {
  const { chromium } = createRequire(path.resolve(__dirname, '../frontend/package.json'))('playwright');
  const origine = process.argv[2];
  (async () => {
    const browser = await chromium.launch({ executablePath: process.env.CIRCUIT_CHROME || '/usr/bin/google-chrome', headless: false });
    try {
      await verifierReprise(browser, origine);
      process.stdout.write('Reprise de la copie et des repères vérifiée.\n');
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    process.stderr.write(`${error.stack}\n`);
    process.exitCode = 1;
  });
}
