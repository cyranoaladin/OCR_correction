const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdirSync, mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');
const { contraste } = require('./contraste.cjs');
const axe = require('axe-core');

const root = path.resolve(__dirname, '../..');
const serverCode = `
import os, sys, socket
from starlette.staticfiles import StaticFiles
from atelier.api import create_app
from atelier.demo import seed
import uvicorn
sock = socket.socket()
sock.bind(('127.0.0.1', 0))
sock.listen()
os.environ['ATELIER_PORT'] = str(sock.getsockname()[1])
os.environ['ATELIER_PURGE_REGISTRY'] = sys.argv[1] + '/registre'
app = create_app(sys.argv[1] + '/data')
fixture = seed(app.state.store)
app.router.routes[:] = [route for route in app.routes if getattr(route, 'name', None) != 'atelier']
app.mount('/', StaticFiles(directory=sys.argv[2], html=True))
import json
print(json.dumps(dict(fixture, port=sock.getsockname()[1])), flush=True)
uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False)).run(sockets=[sock])
`;

async function routeAndFocus(page, origin, fixture) {
  await page.goto(origin);
  await page.getByRole('heading', { name: 'Tableau de bord', exact: true }).waitFor();
  await page.getByRole('link', { name: 'Classes', exact: true }).click();
  await page.waitForFunction(() => document.title.startsWith('Classes') && document.activeElement?.id === 'main');
  assert.match(await page.locator('[data-annonce-navigation]').innerText(), /^Classes/);
  await page.goBack();
  await page.waitForFunction(() => document.title.startsWith('Tableau de bord') && document.activeElement?.id === 'main');

  const assessment = `${origin}/#/evaluations/${fixture.assessment_id}/documents?cible=sujet`;
  await page.goto(assessment);
  await page.waitForFunction(() => document.activeElement?.id === 'regler-sujet');
  assert.match(await page.title(), /Variation d’un trinôme/);
  const copy = `${origin}/#/copies/${fixture.copy_id}/lecture`;
  await page.goto(copy);
  await page.getByRole('heading', { name: 'Transcription', exact: true }).waitFor();
  const { copy: { page_ids: pages } } = await (await page.request.get(origin + '/api/v1/copies/' + fixture.copy_id)).json();
  await page.goto(copy + '?cible=masquage&page=' + pages[1]);
  await page.getByRole('heading', { name: 'Masquage de l’identité' }).waitFor();
  await page.waitForFunction(() => document.activeElement?.id === 'regler-masquage');
  assert.equal(await page.getByLabel('Page affichée').inputValue(), String(pages[1]));
  assert.match(await page.title(), /Atelier de correction$/);
  const trace = page.getByRole('button', { name: 'Délimiter un masque' });
  await trace.focus();
  await page.waitForResponse(response => response.ok() && new URL(response.url()).pathname === '/api/v1/state', { timeout: 12000 });
  assert.equal(await trace.evaluate(node => node === document.activeElement), true);
}

async function scanKeyboard(page, origin, fixture) {
  const endpoint = origin + '/api/v1/copies/' + fixture.copy_id;
  const getCopy = async () => (await (await page.request.get(endpoint)).json()).copy;
  const initial = await getCopy();
  const source = initial.page_ids[0];
  const path = `${origin}/#/copies/${fixture.copy_id}/lecture`;
  await page.goto(path);
  const rotation = page.waitForResponse(response => response.ok() && response.url().endsWith(`/pages/${source}`) && response.request().method() === 'PATCH');
  await page.getByRole('button', { name: 'Tourner la page', exact: true }).press('Enter');
  await rotation;
  await page.waitForFunction(() => document.querySelector('.scan-paper img').style.transform.includes('rotate(90deg)'));
  const rotatedVersion = (await getCopy()).version;

  const saved = () => page.waitForResponse(response => response.ok() && response.url() === endpoint && response.request().method() === 'PATCH');
  await page.getByRole('button', { name: 'Vérifier le masquage' }).press('Enter');
  await page.getByRole('button', { name: 'Délimiter un masque' }).press('Enter');
  const x = page.getByLabel('X (%)', { exact: true });
  await x.waitFor();
  assert.equal(await x.evaluate(node => node === document.activeElement), true);
  assert.equal(await page.getByRole('button', { name: 'Tourner la page' }).isDisabled(), true);
  await x.fill('90');
  await page.getByLabel('Largeur (%)', { exact: true }).fill('20');
  await page.getByRole('button', { name: 'Appliquer la zone', exact: true }).press('Enter');
  await page.getByRole('alert').getByText(/zone doit rester dans la page/).waitFor();
  assert.equal((await getCopy()).version, rotatedVersion);
  for (const [label, value] of [['X (%)', '10'], ['Y (%)', '20'], ['Largeur (%)', '30'], ['Hauteur (%)', '40']]) {
    await page.getByLabel(label, { exact: true }).fill(value);
  }
  const maskSaved = saved();
  await page.getByRole('button', { name: 'Appliquer la zone', exact: true }).press('Enter');
  await maskSaved;
  assert.deepEqual((await getCopy()).masks.find(mask => mask.page_id === source), { page_id: source, approved: false, boxes: [[.2, .6, .4, .3]] });

  await page.getByRole('button', { name: 'Revenir à la transcription' }).press('Enter');
  await page.getByRole('button', { name: 'Ajouter une région' }).press('Enter');
  const dessin = page.getByLabel('Tracer au clavier sur la page');
  await dessin.press('ArrowRight');
  await dessin.press('Shift+ArrowDown');
  const regionSaved = page.waitForResponse(response => response.ok() && response.url() === endpoint + '/retouches/confirmer');
  await dessin.press('Enter');
  await regionSaved;
  const regions = (await getCopy()).regions;
  assert.equal(regions.length, initial.regions.length + 1);
  assert.deepEqual(regions.at(-1).box, [.1, .59, .21, .3]);
  await page.getByRole('button', { name: 'Redélimiter la région' }).press('Enter');
  await x.waitFor();
  await x.press('Escape');
  await x.waitFor({ state: 'hidden' });
  assert.equal(await page.getByRole('button', { name: 'Redélimiter la région' }).evaluate(node => node === document.activeElement), true);
  const viewport = page.getByLabel('Visionneuse du scan');
  await viewport.press('+');
  assert.equal(await page.getByRole('button', { name: /Zoom 125%/ }).innerText(), '125%');
  await viewport.press('ArrowRight');
  assert.ok(await viewport.evaluate(node => node.scrollLeft > 0));
  await viewport.press('0');
  assert.equal(await page.getByRole('button', { name: /Zoom 100%/ }).innerText(), '100%');

  await page.getByRole('button', { name: 'Ajouter une région' }).press('Enter');
  await x.waitFor();
  await viewport.press('PageDown');
  await x.waitFor({ state: 'hidden' });
  assert.equal(await page.getByLabel('Page affichée').inputValue(), String(initial.page_ids[1]));
  assert.deepEqual((await getCopy()).regions, regions);
  await viewport.press('PageUp');
  assert.equal(await page.getByLabel('Page affichée').inputValue(), String(source));

  await page.setViewportSize({ width: 390, height: 844 });
  for (let step = 0; step < 13; step += 1) await viewport.press('+');
  assert.equal(await page.getByRole('button', { name: /Zoom 400%/ }).innerText(), '400%');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
}

async function couleursDuMasquage(page, origin, fixture) {
  const dossier = process.env.CIRCUIT_CAPTURES_A11Y;
  if (dossier) mkdirSync(dossier, { recursive: true });
  const erreurs = [];
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${origin}/#/copies/${fixture.copy_id}/lecture?cible=masquage`);
    await page.getByRole('button', { name: 'Délimiter un masque' }).press('Enter');
    const formulaire = page.locator('.scan-drawing-form');
    await formulaire.waitFor();
    const paires = await formulaire.evaluate(form => {
      const fond = getComputedStyle(form).backgroundColor;
      const elements = Object.fromEntries(Array.from(form.querySelectorAll('p.hint, label')).map((el, i) =>
        [`texte ${i + 1}`, [fond, getComputedStyle(el).color]]));
      const select = document.querySelector('.sidebar-bottom select');
      const menu = getComputedStyle(select);
      return { ...elements, bordureDuSelect: [menu.backgroundColor, menu.borderColor] };
    });
    for (const [element, couleurs] of Object.entries(paires)) {
      const mesure = contraste(...couleurs);
      const seuil = element === 'bordureDuSelect' ? 3.5 : 4.5;
      if (mesure < seuil) erreurs.push([colorScheme, element, mesure.toFixed(2), seuil]);
    }
    const rotation = page.getByRole('button', { name: 'Tourner la page' });
    assert.ok(await rotation.isDisabled());
    const opacite = await rotation.evaluate(bouton => getComputedStyle(bouton).opacity);
    if (opacite !== '1') erreurs.push([colorScheme, 'bouton désactivé', opacite]);
    await page.evaluate(axe.source);
    const infractions = await formulaire.evaluate(async form => (await window.axe.run(form, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'] },
    })).violations.map(({ id, nodes }) => [id, nodes.map(node => node.target)]));
    if (infractions.length) erreurs.push([colorScheme, infractions]);
    const x = formulaire.getByLabel('X (%)', { exact: true });
    await x.focus();
    const focus = await x.evaluate(champ => {
      const style = getComputedStyle(champ);
      return [style.outlineStyle, style.outlineColor, getComputedStyle(champ.closest('form')).backgroundColor];
    });
    if (focus[0] === 'none' || contraste(focus[1], focus[2]) < 3) erreurs.push([colorScheme, 'focus des coordonnées', focus]);
    if (dossier) await page.screenshot({ path: path.join(dossier, `masquage-coordonnees-focus-${colorScheme}-1440x900.png`) });
    await x.press('Escape');
    await formulaire.waitFor({ state: 'hidden' });
  }
  assert.deepEqual(erreurs, [], JSON.stringify(erreurs));
}

async function main() {
  const dist = path.resolve(process.env.ATELIER_RECETTE_DIST ?? path.join(root, 'frontend/dist'));
  verifierBuild(dist);
  const temp = mkdtempSync(path.join(tmpdir(), 'atelier-scan-accessible-'));
  const env = { ...process.env, PYTHONPATH: path.join(root, 'backend'), PYTHONDONTWRITEBYTECODE: '1' };
  delete env.OPENAI_API_KEY;
  const server = spawn(path.join(root, '.venv/bin/python'), ['-u', '-c', serverCode, temp, dist], { cwd: root, env });
  server.stderr.pipe(process.stderr);
  const output = readline.createInterface({ input: server.stdout });
  let browser;
  try {
    const fixture = await new Promise((resolve, reject) => {
      output.once('line', line => resolve(JSON.parse(line)));
      server.once('error', reject);
      server.once('exit', code => reject(new Error(`Serveur de test arrêté (${code}).`)));
    });
    const origin = `http://127.0.0.1:${fixture.port}`;
    await verifierBuildServi(origin, dist);
    browser = await chromium.launch({ executablePath: process.env.ATELIER_RECETTE_BROWSER ?? '/usr/bin/google-chrome', headless: true });
    for (const [nom, verifier] of Object.entries({ M8: scanKeyboard, M9: routeAndFocus, P5: couleursDuMasquage })) {
      if (process.argv[2] && process.argv[2] !== nom) continue;
      const page = await browser.newPage();
      page.setDefaultTimeout(6000);
      await page.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
      await page.addInitScript(workspace => sessionStorage.setItem('atelier-workspace', String(workspace)), fixture.workspace_id);
      await verifier(page, origin, fixture);
      await page.close();
      console.log(`${nom} validé dans Chrome.`);
    }
  } finally {
    await browser?.close();
    output.close();
    if (server.exitCode === null && server.signalCode === null) {
      await new Promise(resolve => { server.once('close', resolve); server.kill(); });
    }
    rmSync(temp, { recursive: true, force: true });
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
