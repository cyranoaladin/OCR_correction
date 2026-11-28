const assert = require('node:assert/strict');

async function focusAuClavier(page, selecteur) {
  for (let i = 0; i < 60; i++) {
    if (await page.evaluate(selector => document.activeElement.matches(selector), selecteur)) return;
    await page.keyboard.press('Tab');
  }
  throw new Error(`Contrôle non atteint au clavier : ${selecteur}`);
}

async function dixQuestions(browser, origine) {
  const page = await browser.newPage();
  try {
    await page.goto(`${origine}/copie/D26`);
    const champs = page.locator('[data-grade-form] [data-max-units]');
    assert.equal(await champs.count(), 10);
    await focusAuClavier(page, '#points-1\\.1');
    await page.keyboard.press('Tab');
    assert.equal(await champs.nth(1).evaluate(el => el === document.activeElement), true);
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.insertText('0,3');
    assert.equal(await champs.first().getAttribute('aria-invalid'), 'true');
    assert.match(await champs.first().getAttribute('aria-describedby'), /erreur-1\.1/);
    assert.equal(await page.locator('[data-score-count]').textContent(), '0');
    await page.keyboard.press('Control+a');
    await page.keyboard.insertText('0');
    await page.keyboard.press('ArrowUp');
    assert.equal(await champs.first().inputValue(), '0,25');
    await page.keyboard.press('ArrowDown');
    assert.equal(await champs.first().inputValue(), '0');
    await page.keyboard.press('ArrowDown');
    assert.equal(await champs.first().inputValue(), '0');
    for (let i = 0; i < 10; i++) {
      assert.equal(await champs.nth(i).evaluate(el => el === document.activeElement), true);
      if (i > 0) await page.keyboard.insertText('0');
      await page.keyboard.press('Enter');
    }
    assert.equal(await page.locator('[data-score-count]').textContent(), '10');
    assert.match(await page.locator('[data-notation-appui]').innerText(), /Barème de la question 3\.3/);
    assert.equal(await page.locator('button[value="preparer_verrouillage"]').evaluate(el => el === document.activeElement), true);
    await page.keyboard.press('Enter');
    await page.waitForURL('**/confirmation-verrouillage');
    await focusAuClavier(page, 'form[action$="/verrouiller"] button[type="submit"]');
    await page.keyboard.press('Enter');
    await page.waitForURL('**/copie/D26');
    assert.match(await page.locator('main').innerText(), /Verrouillée/);
  } finally {
    await page.close();
  }
}

async function relirePendantSauvegarde(browser, origine, copie, derniereValeur, saisieValide) {
  const page = await browser.newPage();
  const maintenant = new Date('2026-11-27T15:00:00Z');
  await page.clock.install({ time: maintenant });
  await page.clock.pauseAt(new Date(maintenant.getTime() + 1000));
  let servir;
  const attente = new Promise(resolve => { servir = resolve; });
  let premiereRequete;
  const envoi = new Promise(resolve => { premiereRequete = resolve; });
  let requetes = 0;
  const urlBrouillon = `**/copie/${copie}/brouillon`;
  try {
    await page.route(urlBrouillon, async route => {
      requetes++;
      const response = await route.fetch();
      premiereRequete({ response, charge: route.request().postDataJSON() });
      await attente;
      await route.fulfill({ response });
    }, { times: 1 });
    await page.goto(`${origine}/copie/${copie}`);
    const champs = page.locator('[data-grade-form] [data-max-units]');
    for (const champ of await champs.all()) await champ.fill('0');
    await champs.first().fill('0,25');
    await page.clock.fastForward(1900);
    assert.equal(requetes, 0);
    await page.clock.fastForward(100);
    const { response, charge } = await envoi;
    assert.equal(response.status(), 200);
    assert.equal(charge.points['1.1'], '0,25');
    await page.locator('button[value="preparer_verrouillage"]').click({ noWaitAfter: true });
    await champs.first().fill(derniereValeur);
    servir();
    if (saisieValide) {
      await page.waitForURL('**/confirmation-verrouillage');
      assert.match(await page.locator('.grading-table tbody tr').first().textContent(), /0,5\s*\/ 1,5/);
    } else {
      await page.getByText('Saisie non enregistrée').waitFor();
      const dernierBrouillon = page.waitForResponse(urlBrouillon, {timeout: 3000});
      await page.clock.fastForward(2000);
      const resultat = await dernierBrouillon;
      assert.equal(resultat.status(), 200);
      assert.ok((await resultat.json()).erreurs['1.1']);
      assert.equal(await champs.first().inputValue(), derniereValeur);
      assert.equal(page.url(), `${origine}/copie/${copie}`);
    }
  } finally {
    servir();
    await page.close();
  }
}

async function conserverLeBrouillonEnConflit(browser, origine) {
  const contexte = await browser.newContext();
  try {
    const maintenant = new Date('2026-11-27T15:00:00Z');
    const premier = await contexte.newPage();
    const second = await contexte.newPage();
    for (const page of [premier, second]) {
      await page.clock.install({ time: maintenant });
      await page.clock.pauseAt(new Date(maintenant.getTime() + 1000));
      await page.goto(`${origine}/copie/D28`);
    }
    const brouillon = '**/copie/D28/brouillon';
    const initiateur = premier.locator('[data-max-units]').first();
    const champs = second.locator('[data-max-units]');
    const revision = await second.locator('input[name="revision"]').inputValue();
    await initiateur.fill('0,25');
    const accepte = premier.waitForResponse(brouillon);
    await premier.clock.fastForward(2000);
    assert.equal((await accepte).status(), 200);
    await premier.getByText(/Brouillon enregistré à /).waitFor();

    await champs.first().fill('0,3');
    const zeros = second.getByRole('button', { name: 'Mettre 0 aux questions vides' });
    second.once('dialog', dialogue => dialogue.dismiss());
    await zeros.click();
    assert.equal(await champs.nth(1).inputValue(), '');
    second.once('dialog', dialogue => dialogue.accept());
    await zeros.click();
    assert.equal(await champs.first().inputValue(), '0,3');
    assert.equal(await champs.last().inputValue(), '0');
    assert.equal(await second.locator('[data-score-count]').textContent(), '9');
    let requetes = 0;
    second.on('request', requete => {
      if (new URL(requete.url()).pathname.endsWith('/brouillon')) requetes++;
    });
    const refuse = second.waitForResponse(brouillon);
    await second.clock.fastForward(2000);
    assert.equal((await refuse).status(), 409);
    await second.getByRole('link', { name: 'Consulter le brouillon enregistré' }).waitFor();
    assert.equal(await second.locator('input[name="revision"]').inputValue(), revision);
    assert.equal(await champs.first().inputValue(), '0,3');
    await champs.first().fill('0,5');
    await second.clock.fastForward(4000);
    assert.equal(requetes, 1);
    assert.equal((await premier.reload()).status(), 200);
    assert.equal(await initiateur.inputValue(), '0,25');
  } finally {
    await contexte.close();
  }
}

async function verifierNotation(browser, origine) {
  await dixQuestions(browser, origine);
  await relirePendantSauvegarde(browser, origine, 'D27', '0,50', true);
  await relirePendantSauvegarde(browser, origine, 'D29', '0,3', false);
  await conserverLeBrouillonEnConflit(browser, origine);
}

module.exports = { verifierNotation };
