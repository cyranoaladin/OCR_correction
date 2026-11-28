// Recette Playwright d’un onglet Atelier sur un serveur local fictif.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const dossier = path.resolve(__dirname, '../dist');
const etat = { workspaces: [], groups: [], students: [], assessments: [] };

async function attendre(controle) {
  for (let essai = 0; essai < 100; essai++) {
    if (await controle()) return;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  assert.fail('La condition de la recette n’a pas été atteinte.');
}

async function verifier(page, origine) {
  const intervalle = 5000;
  let appels = 0;
  let echec = false;
  let travaux = false;
  let attente;
  await page.clock.install();
  await page.addInitScript(() => {
    let visible = true;
    window.rendusAtelier = 0;
    window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
      supportsFiber: true,
      inject: () => 1,
      onCommitFiberRoot: () => { window.rendusAtelier += 1; },
    };
    window.lecturesEvaluation = 0;
    const lire = window.fetch.bind(window);
    window.fetch = (url, options) => {
      if (url === '/api/v1/assessments/1') window.lecturesEvaluation += 1;
      return lire(url, options);
    };
    Object.defineProperty(document, 'visibilityState', { get: () => visible ? 'visible' : 'hidden' });
    window.afficherOngletPourRecette = afficher => {
      visible = afficher;
      document.dispatchEvent(new Event('visibilitychange'));
    };
  });
  await page.route('**/api/v1/state?*', async route => {
    appels += 1;
    await attente;
    if (echec) await route.abort('connectionrefused');
    else await route.fulfill({ json: { ...etat, jobs: travaux ? [{ id: 1, state: 'running' }] : [] } });
  });
  await page.goto(origine + '/#/guide');
  const bandeau = page.locator('.topline');
  await bandeau.getByText('Session locale').waitFor();
  await attendre(() => appels === 1);
  await page.waitForFunction(() => window.rendusAtelier >= 2);
  const rendus = await page.evaluate(() => window.rendusAtelier);

  await page.evaluate(() => window.afficherOngletPourRecette(false));
  await page.clock.runFor(3 * intervalle);
  assert.equal(appels, 1, 'aucun sondage dans l’onglet masqué');

  let relacher;
  attente = new Promise(resolve => { relacher = resolve; });
  await page.evaluate(() => window.afficherOngletPourRecette(true));
  await attendre(() => appels === 2);
  await page.clock.runFor(3 * intervalle);
  assert.equal(appels, 2, 'une requête en cours au maximum');
  attente = undefined;
  const recue = page.waitForResponse(response => response.url().includes('/api/v1/state?'));
  relacher();
  await recue;
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
  assert.equal(await page.evaluate(() => window.rendusAtelier), rendus, 'aucun rendu après une réponse identique');

  echec = true;
  const perdue = bandeau.getByText(/Connexion perdue depuis/);
  const premierEchec = page.waitForEvent('requestfailed');
  await page.clock.runFor(intervalle + 100);
  await premierEchec;
  assert.equal(await perdue.count(), 0);
  const secondEchec = page.waitForEvent('requestfailed');
  await page.clock.runFor(intervalle);
  await secondEchec;
  await perdue.waitFor();
  const texte = await perdue.innerText();
  assert.match(texte, /\d\d:\d\d/);
  const autreEchec = page.waitForEvent('requestfailed');
  await page.clock.runFor(intervalle);
  await autreEchec;
  assert.equal(await perdue.innerText(), texte);
  echec = false;
  await page.clock.runFor(intervalle);
  await bandeau.getByText('Session locale').waitFor();
  assert.equal(await perdue.count(), 0);

  await page.route('**/api/v1/assessments/1', async route => {
    await route.fulfill({ json: {
      assessment: { id: 1, title: 'Évaluation fictive', group_id: 1, profile: 'Mathématiques', date: '2026-11-27' },
      circuit_active: true,
      copies: [], pages: [], documents: [], roster: [],
    } });
  });
  await page.goto(origine + '/#/evaluations/1/circuit');
  await page.getByRole('heading', { name: 'Évaluation fictive' }).waitFor();
  const lectures = () => page.evaluate(() => window.lecturesEvaluation);
  await page.clock.runFor(intervalle);
  assert.equal(await lectures(), 1, 'aucun sondage détaillé sans travail actif');
  await page.evaluate(() => window.afficherOngletPourRecette(false));
  await page.evaluate(() => window.afficherOngletPourRecette(true));
  await attendre(async () => await lectures() === 2);
  travaux = true;
  await page.clock.runFor(intervalle + 100);
  await attendre(async () => await lectures() === 3);
  await page.clock.runFor(2500);
  await attendre(async () => await lectures() >= 4);
}

async function main() {
  verifierBuild();
  const serveur = http.createServer((requete, reponse) => {
    const chemin = new URL(requete.url, 'http://localhost').pathname;
    const asset = /^\/assets\/[\w.-]+$/.test(chemin);
    const fichier = chemin === '/' ? 'index.html' : asset ? chemin.slice(1) : null;
    if (!fichier || !fs.existsSync(path.join(dossier, fichier))) {
      reponse.writeHead(404).end();
      return;
    }
    const media = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2' };
    reponse.writeHead(200, { 'Content-Type': media[path.extname(fichier)] || 'application/octet-stream' });
    fs.createReadStream(path.join(dossier, fichier)).pipe(reponse);
  });
  await new Promise(resolve => serveur.listen(0, '127.0.0.1', resolve));
  let navigateur;
  try {
    const origine = `http://127.0.0.1:${serveur.address().port}`;
    await verifierBuildServi(origine);
    navigateur = await chromium.launch({ executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome', headless: true });
    const page = await navigateur.newPage();
    page.setDefaultTimeout(5000);
    await verifier(page, origine);
    console.log('Onglet masqué, reprise, sondage unique, état inchangé, coupure et détails d’évaluation vérifiés.');
  } finally {
    await navigateur?.close();
    serveur.close();
  }
}

main().catch(erreur => { console.error(erreur); process.exitCode = 1; });
