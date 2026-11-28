const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { verifierReprise } = require('./test_reprise.cjs');
const { verifierArbitrageRetours } = require('./test_arbitrage_retours.cjs');
const { verifierNotation } = require('./test_notation.cjs');
const { verifierAccessibilite } = require('./test_accessibilite.cjs');
const { verifierBuild } = require('../frontend/tests/build-verifie.cjs');

const { chromium } = createRequire(path.resolve(__dirname, '../frontend/package.json'))('playwright');
const python = process.env.CIRCUIT_PYTHON || 'python3';
const chrome = process.env.CIRCUIT_CHROME || '/usr/bin/google-chrome';
const pythonEnv = { ...process.env, PYTHONDONTWRITEBYTECODE: '1' };
const dossierCaptures = process.env.CIRCUIT_CAPTURES;
const prefix = '/correction-demo';

const serverProgram = `
import os
import sys
from werkzeug.serving import make_server
from app import demo_wsgi, enseignant_wsgi

base, prefix = sys.argv[1:]
if prefix:
    os.environ["CIRCUIT_DEMO"] = base
    app = demo_wsgi()
else:
    os.environ["CIRCUIT_EVALUATION"] = base
    app = enseignant_wsgi()

def with_prefix(environ, respond):
    path = environ["PATH_INFO"]
    if not path.startswith(prefix + "/"):
        respond("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Page introuvable"]
    environ["PATH_INFO"] = path[len(prefix):]
    environ["HTTP_X_FORWARDED_PREFIX"] = prefix
    return app(environ, respond)

server = make_server("127.0.0.1", 0, with_prefix if prefix else app)
print(server.server_port, flush=True)
server.serve_forever()
`;

async function startServer(base, mount, processes) {
  const child = spawn(python, ['-u', '-c', serverProgram, base, mount], {
    cwd: __dirname,
    env: pythonEnv,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  processes.push(child);
  let errors = '';
  child.stderr.on('data', (chunk) => { errors = (errors + chunk).slice(-5000); });

  return new Promise((resolve, reject) => {
    const lines = readline.createInterface({ input: child.stdout });
    const timeout = setTimeout(() => reject(new Error(`Démarrage du circuit expiré. ${errors}`)), 5000);
    child.once('error', (error) => { clearTimeout(timeout); reject(error); });
    child.once('exit', (code) => {
      clearTimeout(timeout);
      reject(new Error(`Le serveur de recette a quitté avec le code ${code}. ${errors}`));
    });
    lines.once('line', (line) => {
      clearTimeout(timeout);
      lines.close();
      if (!/^\d+$/.test(line)) {
        reject(new Error(`Port invalide : ${line}`));
        return;
      }
      resolve(`http://127.0.0.1:${line}${mount}`);
    });
  });
}

function seed(base) {
  execFileSync(python, [path.join(__dirname, 'creer_demo.py'), base, '--etapes'], { env: pythonEnv });
}

const programmeClasse = `
from pathlib import Path
import sys
from creer_demo import PAGES, page

racine = Path(sys.argv[1]) / "01_pages"
for numero in range(7, 31):
    copie = f"D{numero:02d}"
    dossier = racine / copie
    dossier.mkdir()
    for indice, contenu in enumerate(PAGES, 1):
        page(contenu, dossier / f"p{indice:02d}_vue.jpg", f"Copie fictive {copie} · page {indice}")
`;

function completerClasse(base) {
  execFileSync(python, ['-c', programmeClasse, base], { cwd: __dirname, env: pythonEnv });
  fs.writeFileSync(path.join(base, 'prive/correspondance.json'), JSON.stringify({
    copies: { D08: { nom: 'Inès Témoin' } },
  }));
}

async function capturer(page, nom) {
  if (dossierCaptures) {
    fs.mkdirSync(dossierCaptures, { recursive: true });
    await page.screenshot({ path: path.join(dossierCaptures, `${nom}.png`) });
  }
}

function ecrireCorrectionFictive(base, fiche) {
  const bareme = JSON.parse(fs.readFileSync(path.join(base, '00_references/bareme_valide.json'), 'utf8'));
  const criteres = bareme.questions.flatMap((question) => question.criteres.map((critere, index) => {
    const unites = question.id === '1.1' && index === 0 ? 2 : 0;
    return { id: critere.id, unites, preuve: 'Justification en marge de la copie fictive.', ...(unites ? { page_pdf: 2 } : {}) };
  }));
  const dossier = path.join(base, '03_corrections', fiche.copie);
  fs.mkdirSync(dossier, { recursive: true });
  fs.writeFileSync(path.join(dossier, 'decisions_finales.json'), JSON.stringify({ ...fiche, criteres }));
}

function ecrireBilanFictif(base, fiche) {
  const { copie, evaluation_id } = fiche;
  const dossier = path.join(base, '04_bilans', copie);
  fs.mkdirSync(dossier, { recursive: true });
  fs.writeFileSync(path.join(dossier, 'bilan.json'), JSON.stringify({
    copie,
    evaluation_id,
    appreciation: 'Bilan fictif relu à partir des points définitifs.',
    questions: [{ id: '1.1', retour: 'Explicite la justification.' }],
    annotations: [{ page: 1, y_pct: 35, critere: '1.1.1', texte: 'Situe la justification.' }],
    plan_de_travail: ['Reprendre la preuve en trois étapes.'],
  }));
}

async function verifierParcours(browser, origine, base) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 920 } });
  page.setDefaultTimeout(5000);
  try {
    assert.equal((await page.goto(`${origine}/copie/D01`)).status(), 200);
    assert.match(await page.locator('[data-etapes-copie] [aria-current="step"]').innerText(), /Notation/);
    const champs = page.locator('input[name^="points_"]');
    assert.ok(await champs.count() >= 2);
    for (const champ of await champs.all()) {
      await champ.fill('0');
    }
    await page.evaluate(() => {
      window.addEventListener('submit', (event) => {
        event.target.addEventListener('formdata', (donnees) => {
          sessionStorage.setItem('recette-envoi-saisie', JSON.stringify({
            action: donnees.formData.get('action'), boutonDesactive: event.submitter.disabled,
          }));
        }, { once: true });
      }, { once: true });
    });
    await page.locator('button[value="preparer_verrouillage"]').click();
    await page.waitForURL('**/confirmation-verrouillage');
    const envoiSaisie = await page.evaluate(() => JSON.parse(sessionStorage.getItem('recette-envoi-saisie')));
    assert.deepEqual(envoiSaisie, { action: 'preparer_verrouillage', boutonDesactive: true });
    await page.locator('form[action$="/verrouiller"] button[type="submit"]').click();
    await page.waitForURL('**/copie/D01');
    assert.equal(await page.locator('input[name^="points_"]').count(), 0);
    assert.match(await page.locator('[data-etapes-copie] [aria-current="step"]').innerText(), /Vérification IA/);

    const lienFiche = await page.getByRole('link', { name: 'Télécharger la fiche IA' }).getAttribute('href');
    const fiche = await (await page.request.get(origine + lienFiche)).json();
    assert.deepEqual(Object.keys(fiche).sort(), ['copie', 'evaluation_id', 'reference_verification']);
    ecrireCorrectionFictive(base, { ...fiche, reference_verification: '0'.repeat(64) });
    await page.reload();
    assert.match(await page.locator('main').innerText(), /Fichier de correction refusé/);
    assert.equal(await page.locator('form[action$="/verifier"] button[type="submit"]').isDisabled(), true);
    ecrireCorrectionFictive(base, fiche);
    await page.reload();
    await page.locator('form[action$="/verifier"] button[type="submit"]').click();
    await page.waitForURL('**/copie/D01/arbitrage');
    assert.match(await page.locator('[data-etapes-copie] [aria-current="step"]').innerText(), /Arbitrage/);
    assert.equal(await page.locator('[data-arbitrages-en-attente] form[action$="/arbitrage/1.1"]').isVisible(), true);
    await capturer(page, 'arbitrage');
    const preuve = page.locator('[data-ouvrir-scan][data-page-physique="2"]').first();
    await preuve.focus();
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('[data-page-select]').inputValue(), '2');
    const arbitrage = page.locator('form[action$="/arbitrage/1.1"]');
    await arbitrage.locator('input[value="accepter"]').check();
    const pointsRetenus = arbitrage.locator('input[name="points_acceptes"]');
    assert.equal(await pointsRetenus.inputValue(), '0,5');
    await pointsRetenus.fill('0,25');
    await arbitrage.locator('input[name="motif"], textarea[name="motif"]').fill('Justification vue sur le scan fictif.');
    await arbitrage.locator('button[type="submit"]').click();

    const secondaires = page.locator('[data-arbitrages-secondaires]');
    const comparaison = secondaires.locator('[data-arbitrage-secondaire]').first();
    assert.equal(await comparaison.isVisible(), false);
    const ouvrirComparaisons = secondaires.locator('summary').first();
    await ouvrirComparaisons.focus();
    await ouvrirComparaisons.press('Enter');
    assert.equal(await comparaison.isVisible(), true);
    assert.match(await comparaison.locator('summary').first().innerText(), /Hausse partielle/);

    ecrireBilanFictif(base, fiche);
    await page.locator('a[href$="/copie/D01/bilan"]').first().click();
    assert.match(await page.locator('main').innerText(), /Situe la justification/);
    await page.locator('[data-action-bilan="relire"]').click();
    await page.waitForURL('**/copie/D01/bilan#validation-bilan');
    await page.locator('form[action$="/valider-bilan"] button[type="submit"]').click();
    assert.match(await page.locator('main').innerText(), /Bilan validé/i);
    await capturer(page, 'bilan');

    const params = new URLSearchParams({ source: 'D01', question: '1.1', origine: 'arbitrage' });
    assert.equal((await page.goto(`${origine}/harmonisation?${params}`)).status(), 200);
    await page.locator('input[name="cibles"][value="D04"]').check();
    await page.locator('input[name="points_D04"]').fill('1,5');
    await page.locator('input[name="motif"], textarea[name="motif"]').fill('Même justification vérifiée sur les deux scans fictifs.');
    await page.locator('button[value="apercu"]').click();
    await capturer(page, 'harmonisation');
    await page.locator('input[name="depassement_confirme"]').check();
    await page.locator('button[value="confirmer"]').click();

    assert.equal((await page.goto(`${origine}/copie/D04/bilan`)).status(), 200);
    assert.match(await page.locator('main').innerText(), /17,75/);
    await page.locator('form[action$="/valider-bilan"] button[type="submit"]').click();
    assert.match(await page.locator('main').innerText(), /Bilan validé/i);
    await page.locator('[data-modifier-retours]').click();
    const editeur = page.locator('form[data-editer-retours]');
    await editeur.getByRole('link', { name: 'Questions', exact: true }).click();
    assert.equal(await page.locator('#editer-questions').evaluate(element => element === document.activeElement), true);
    assert.match(await editeur.locator('[data-points-retenus="1.1"]').innerText(), /1,5\s*\//);
    await capturer(page, 'editeur');
    const appreciation = editeur.getByRole('textbox', { name: 'Appréciation', exact: true });
    const originale = await appreciation.inputValue();
    const appreciationRelue = 'Le raisonnement est solide.\nJustifie le passage à la limite.';
    await appreciation.press('End');
    await appreciation.fill(appreciationRelue);
    const etat = editeur.locator('[data-retours-etat]');
    assert.match(await etat.innerText(), /Saisie non enregistrée/);
    const urlEditeur = page.url();
    const dialogue = page.waitForEvent('dialog');
    const quitter = page.getByRole('link', { name: /Note finale et bilan/ }).click({ noWaitAfter: true });
    const avertissement = await dialogue;
    assert.equal(avertissement.type(), 'beforeunload');
    await avertissement.dismiss();
    await quitter;
    assert.equal(page.url(), urlEditeur);
    assert.equal(await appreciation.inputValue(), appreciationRelue);
    assert.equal(await page.evaluate(texte => JSON.stringify(localStorage).includes(texte), appreciationRelue), false);
    await appreciation.fill(originale);
    assert.match(await etat.innerText(), /après l’enregistrement/);
    await appreciation.fill(appreciationRelue);
    await editeur.getByRole('button', { name: 'Enregistrer les retours' }).click();
    assert.match(await page.locator('main').innerText(), /Révision à valider/);
    assert.match(await page.locator('main').innerText(), /17,75/);
    await page.locator('form[action$="/valider-bilan"] button[type="submit"]').click();
    await page.locator('[data-modifier-retours]').click();
    assert.equal(await editeur.getByRole('textbox', { name: 'Appréciation', exact: true }).inputValue(), appreciationRelue);
    await editeur.getByRole('button', { name: 'Enregistrer les retours' }).click();
    assert.match(await page.locator('main').innerText(), /Bilan validé/i);
    await page.locator('a[href$="/copie/D04/restitution"]').first().click();
    const restitution = await page.locator('main').innerText();
    assert.match(restitution, /Aperçu élève/);
    assert.match(restitution, /Bilan validé/);
    assert.match(restitution, /Comment ta copie a été corrigée/);
    assert.match(restitution, /17,75/);
    assert.match(restitution, /Le raisonnement est solide/);
    assert.doesNotMatch(restitution, /Même justification vérifiée sur les deux scans fictifs/);
    await capturer(page, 'restitution');
    await page.setViewportSize({ width: 390, height: 844 });
    const positionRetour = await page.getByRole('heading', { name: 'Appréciation' }).boundingBox();
    const positionScan = await page.locator('[data-visionneuse]').boundingBox();
    assert.ok(positionRetour.y < positionScan.y, 'La restitution commence par les retours sur mobile.');
    await page.getByRole('link', { name: 'Voir le scan' }).click();
    await page.waitForURL('**/restitution#scan-restitution');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await capturer(page, 'restitution-mobile');
  } finally {
    await page.close();
  }
}

async function verifierRecherche(browser, origine) {
  for (const javaScriptEnabled of [true, false]) {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, javaScriptEnabled });
    page.setDefaultTimeout(5000);
    try {
      assert.equal((await page.goto(`${origine}/`)).status(), 200);
      assert.equal(await page.locator('[data-copie-ligne]').count(), 30);
      if (javaScriptEnabled) {
        await capturer(page, 'tableau-mobile');
        await page.setViewportSize({ width: 1440, height: 920 });
        await capturer(page, 'tableau');
        await page.setViewportSize({ width: 390, height: 844 });
      }
      const recherche = page.locator('[data-recherche-copies]');
      await recherche.getByRole('searchbox', { name: 'Code de copie ou nom' }).fill('Ines temoin');
      await recherche.getByRole('searchbox').press('Enter');
      await page.waitForURL(url => url.searchParams.get('etat') === 'toutes' && url.hash === '#file-copies');
      assert.equal(new URL(page.url()).searchParams.has('q'), false);
      assert.equal(await page.locator('[data-copie-ligne]').count(), 1);
      assert.match(await page.locator('[data-copie-ligne="D08"]').innerText(), /Inès Témoin/);
      await page.locator('[data-code-file="a_noter"]').click();
      const filtre = new URL(page.url());
      assert.equal(filtre.searchParams.get('etat'), 'a_noter');
      assert.equal(filtre.searchParams.has('q'), false);
      assert.equal(filtre.hash, '#file-copies');
      const action = page.locator('[data-copie-ligne="D08"] a').first();
      assert.equal(await action.evaluate(lien => new URL(lien.href).searchParams.has('q')), false);
      await recherche.getByRole('searchbox').fill('D31');
      await recherche.getByRole('button', { name: 'Rechercher' }).click();
      assert.equal(await page.locator('[data-copies-vides]').isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    } finally {
      await page.close();
    }
  }
}

async function verifierBilanMobile(browser, origine) {
  const page = await browser.newPage({ viewport: { width: 320, height: 720 }, isMobile: true, hasTouch: true });
  try {
    for (const [vue, titre] of [['bilan', 'Note finale et bilan'], ['retours', 'Modifier les retours']]) {
      assert.equal((await page.goto(`${origine}/copie/D04/${vue}`)).status(), 200);
      assert.equal(await page.getByRole('heading', { name: titre, exact: true }).isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    }
    await page.getByRole('link', { name: 'Plan de travail', exact: true }).tap();
    await page.waitForURL('**/retours#editer-plan');
    const enregistrer = await page.getByRole('button', { name: 'Enregistrer les retours' }).boundingBox();
    assert.ok(enregistrer.height >= 44, 'Le bouton tactile garde au moins 44 px de hauteur.');
    await capturer(page, 'editeur-mobile');
  } finally {
    await page.close();
  }
}

async function verifierBilanSansIA(browser, origine) {
  const page = await browser.newPage({ viewport: { width: 768, height: 1024 } });
  try {
    await page.goto(`${origine}/copie/D02`);
    const etapes = page.locator('[data-etapes-copie]');
    assert.ok(await etapes.locator('[data-etape="notation"][data-progression="terminee"] [aria-hidden="true"]').getByText('✓').isVisible());
    assert.equal(await etapes.locator('[data-etape="arbitrage"][data-progression="a_venir"]').getByText('✓').count(), 0);
    const sortie = page.getByText('Terminer sans vérification IA', { exact: true });
    await sortie.focus();
    await sortie.press('Enter');
    const motif = 'La lecture de cette copie fictive mérite une correction humaine.';
    await page.getByRole('textbox', { name: 'Motif' }).fill(motif);
    await page.getByRole('button', { name: 'Confirmer et ouvrir le bilan' }).click();
    await page.waitForURL('**/copie/D02/bilan');
    assert.match(await page.locator('main').innerText(), /Copie terminée sans vérification IA/);
    assert.match(await etapes.locator('[data-etape="verification"][data-progression="non_faite"]').innerText(), /Vérification IA\s*:\s*non faite/);
    assert.match(await etapes.locator('[data-etape="arbitrage"][data-progression="sans_objet"]').innerText(), /Arbitrage\s*:\s*sans objet/);
    assert.equal(await etapes.locator('[data-progression="non_faite"], [data-progression="sans_objet"]').getByText('✓').count(), 0);
    assert.ok(await etapes.getByText(motif, { exact: false }).isVisible());
    await capturer(page, 'bilan-sans-verification');
    await page.locator('[data-modifier-retours]').click();
    await page.getByRole('textbox', { name: 'Appréciation', exact: true }).fill('Bilan relu par le professeur.');
    await page.getByRole('button', { name: 'Enregistrer les retours' }).click();
    await page.locator('form[action$="/valider-bilan"] button').click();
    await page.getByRole('link', { name: 'Aperçu élève', exact: true }).click();
    const contenu = await page.locator('main').innerText();
    assert.match(contenu, /La note repose sur la correction du professeur/);
    assert.doesNotMatch(contenu, /confronté sa note|mérite une correction humaine/);
  } finally {
    await page.close();
  }
}

async function verifierRevue(browser, origine) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 920 } });
  page.setDefaultTimeout(5000);
  try {
    const chemin = '/revue?question=1.1&gauche=D01&droite=D04';
    assert.equal((await page.goto(origine + chemin)).status(), 200);
    assert.equal(await page.locator('[data-revue-matrice] [data-revue-ligne]').count(), 30);
    const comparaison = page.locator('[data-revue-comparaison]');
    assert.equal(await comparaison.locator('[data-revue-copie]').count(), 2);
    for (const copie of ['D01', 'D04']) {
      const scan = comparaison.locator(`[data-revue-copie="${copie}"] img`).first();
      await scan.evaluate((element) => element.decode());
    }
    await capturer(page, 'revue');
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  } finally {
    await page.close();
  }
}

async function verifierVisionneuse(browser, origine) {
  const page = await browser.newPage();
  page.setDefaultTimeout(3000);
  try {
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 920 });
      assert.equal((await page.goto(`${origine}/copie/D01`)).status(), 200);
      const points = page.locator('input[name="points_1.1"]');
      await points.fill('1,25');
      await capturer(page, `notation-${width}`);
      await page.locator('[data-page-select]').selectOption('2');
      await page.locator('[data-zoom-select]').selectOption('150');
      await page.locator('[data-zoom-select]').focus();
      await page.keyboard.press('ArrowDown');
      assert.equal(await page.locator('[data-zoom-select]').inputValue(), '200');
      assert.equal(await points.inputValue(), '1,25');
      assert.equal(await page.locator('[data-scan-page]:visible').count(), 1);
      const image = page.locator('[data-scan-page]:visible img');
      const adresse = new URL(await image.getAttribute('src'), origine);
      assert.equal(adresse.pathname, '/page/D01/p02_vue.jpg');
      assert.equal(adresse.searchParams.get('w'), '1600');
      await image.evaluate((node) => node.decode());
      const lecteur = page.locator('[data-visionneuse] [role="region"]');
      await lecteur.focus();
      await page.keyboard.press('PageUp');
      assert.equal(await page.locator('[data-page-select]').inputValue(), '1');
      await page.keyboard.press('Minus');
      assert.equal(await page.locator('[data-zoom-select]').inputValue(), '150');
      assert.equal(await points.inputValue(), '1,25');
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    }
  } finally {
    await page.close();
  }
}

async function verifierDemo(browser, origine, base) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  try {
    const journal = path.join(base, 'prive/circuit/journal.jsonl');
    const avant = fs.readFileSync(journal);
    const redirection = await page.request.get(`${origine}/demarche`, { maxRedirects: 0 });
    assert.equal(redirection.status(), 301);
    assert.match(redirection.headers().location, /\/correction-demo\/$/);

    assert.equal((await page.goto(`${origine}/`)).status(), 200);
    await capturer(page, 'demonstration');
    const routes = ['/copie/D01', '/copie/D02', '/copie/D03/arbitrage', '/copie/D04/bilan', '/copie/D05', '/copie/D06/bilan'];
    for (const route of routes) {
      assert.ok(await page.locator(`a[href="${prefix}${route}"]`).count());
    }
    for (const route of routes) {
      assert.equal((await page.goto(`${origine}${route}`)).status(), 200);
      const ecriture = 'form[method="post"] :is(input:not([type="hidden"]), textarea, select, button):enabled';
      assert.equal(await page.locator(ecriture).count(), 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
      for (const asset of await page.locator('link[rel="stylesheet"], script[src], main img[src]').all()) {
        assert.match(await asset.getAttribute('href') || await asset.getAttribute('src'), /^\/correction-demo\//);
      }
    }
    const refus = await page.request.post(`${origine}/copie/D02/verifier`, { form: { csrf: 'fictif' } });
    assert.equal(refus.status(), 403);
    assert.deepEqual(fs.readFileSync(journal), avant);
  } finally {
    await page.close();
  }
}

async function main() {
  verifierBuild();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'recette-circuit-'));
  const processes = [];
  let browser;
  try {
    const local = path.join(dir, 'local');
    const demo = path.join(dir, 'demo');
    seed(local);
    completerClasse(local);
    seed(demo);
    const address = await startServer(local, '', processes);
    const demoAddress = await startServer(demo, prefix, processes);
    browser = await chromium.launch({ executablePath: chrome, headless: false });
    await verifierAccessibilite(browser, address);
    console.log('Axe WCAG AA et contraste des champs sur quatre écrans aux deux résolutions.');
    await verifierRecherche(browser, address);
    console.log('Recherche par nom et par code sur trente copies, avec et sans JavaScript.');
    await verifierReprise(browser, address);
    console.log('Reprise de la file et de la dernière copie après réouverture vérifiée.');
    await verifierVisionneuse(browser, address);
    console.log('Visionneuse vérifiée sur ordinateur, tablette et mobile.');
    await verifierNotation(browser, address);
    console.log('Dix questions notées au clavier et dernière frappe conservée pendant la sauvegarde.');
    await verifierParcours(browser, address, local);
    console.log('Notation, preuve, arbitrage, harmonisation, retouche, revalidation et restitution vérifiés.');
    await verifierBilanMobile(browser, address);
    console.log('Bilan et éditeur vérifiés sur un écran tactile de 320 px.');
    await verifierBilanSansIA(browser, address);
    console.log('Sortie motivée sans IA et restitution vérifiées sur tablette.');
    await verifierRevue(browser, address);
    console.log('Matrice de trente copies et comparaison de deux scans vérifiées.');
    await verifierArbitrageRetours(browser, address, local);
    console.log('Raccourcis, commentaires types, validation, impression et comparaison de six copies vérifiés.');
    await verifierDemo(browser, demoAddress, demo);
    console.log('Démonstration préfixée vérifiée en lecture seule.');
  } finally {
    await browser?.close();
    await Promise.all(processes.map((child) => {
      if (child.exitCode !== null || child.signalCode !== null) return undefined;
      return new Promise((resolve) => {
        child.once('close', resolve);
        child.kill();
      });
    }));
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
