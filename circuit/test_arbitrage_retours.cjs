const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');

const copie = 'D18';
const preparer = `
import json
import os
from pathlib import Path
import sys
import time
from modele import Circuit, ecrire_json

base, copie = Path(sys.argv[1]), sys.argv[2]
circuit = Circuit(base)
circuit.enregistrer_saisie(copie, dict.fromkeys(circuit.questions, 0), {})
circuit.verrouiller(copie)
criteres = []
for position, question in enumerate(circuit.bareme['questions']):
    for indice, critere in enumerate(question['criteres']):
        gains = [u for u in critere.get('valeurs_unites', [critere['max_unites']]) if u > 0]
        unites = min(gains) if position < 2 and indice == 0 and gains else 0
        info = {'id': critere['id'], 'unites': unites}
        if unites:
            info['preuve'] = 'Justification à relire.' if position == 0 else 'Calcul visible.'
            if position == 1:
                info['page_pdf'] = 2
        criteres.append(info)
fichier = circuit._fichier_ia(copie)
ecrire_json(fichier, {**circuit.fiche_verification(copie), 'criteres': criteres})
maintenant = time.time() + 1
os.utime(fichier, (maintenant, maintenant))
circuit.confronter(copie)
`;

async function verifierArbitrageRetours(browser, origine, base) {
  execFileSync(process.env.CIRCUIT_PYTHON || 'python3', ['-c', preparer, base, copie], { cwd: __dirname });
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  page.setDefaultTimeout(8000);
  try {
    const route = `${origine}/copie/${copie}`;
    assert.equal((await page.goto(`${route}/arbitrage`)).status(), 200);
    const urgences = page.locator('[data-arbitrages-en-attente]');
    const cartes = urgences.locator('[data-arbitrage-question]');
    assert.equal(await cartes.count(), 2);
    const premiere = cartes.first();
    assert.equal(await premiere.locator('[data-preuve-faible]').count(), 1);
    const scan = premiere.getByRole('link', { name: 'Parcourir les pages du scan' });
    await scan.press('Enter');
    assert.equal(new URL(page.url()).hash, '#scan-arbitrage');

    const autre = cartes.nth(1);
    const accepte = premiere.getByRole('radio', { name: 'Accepter la hausse' });
    await page.getByRole('heading', { name: 'Arbitrage', exact: true }).click();
    await page.keyboard.press('a');
    assert.equal(await accepte.isChecked(), false);
    await premiere.locator('[data-raccourcis-arbitrage]').press('a');
    assert.equal(await accepte.isChecked(), true);
    assert.equal(await autre.getByRole('radio', { name: 'Accepter la hausse' }).isChecked(), false);
    const motif = premiere.getByRole('textbox', { name: 'Motif', exact: true });
    assert.equal(await motif.evaluate(element => element === document.activeElement), true);
    await page.keyboard.type('r');
    assert.equal(await motif.inputValue(), 'r');
    assert.equal(await accepte.isChecked(), true);
    await premiere.locator('[data-motif-arbitrage]').selectOption({ label: 'La preuve est confirmée sur le scan.' });
    assert.match(await motif.inputValue(), /confirmée/);
    await premiere.getByRole('button', { name: 'Enregistrer la décision' }).click();
    await page.waitForURL(url => url.hash === '#decision-suivante');
    assert.equal(await cartes.count(), 1);
    const titreSuivant = cartes.first().locator('[data-raccourcis-arbitrage]');
    await titreSuivant.waitFor();
    assert.equal(await titreSuivant.evaluate(element => element === document.activeElement), true);
    await page.keyboard.press('r');
    const derniere = cartes.first();
    assert.equal(await derniere.getByRole('radio', { name: 'Refuser' }).isChecked(), true);
    await derniere.getByRole('textbox', { name: 'Motif', exact: true }).fill('Les éléments ne justifient pas ce crédit.');
    await derniere.getByRole('button', { name: 'Enregistrer la décision' }).click();
    const bilan = page.getByRole('link', { name: 'Note finale et bilan', exact: true });
    await bilan.waitFor();
    assert.equal(await bilan.evaluate(element => element === document.activeElement), true);
    await bilan.click();
    await page.getByRole('link', { name: 'Rédiger les retours' }).click();
    const cible = page.locator('#retour-1');
    await cible.fill('Observation précise.');
    await cible.press('End');
    await page.getByText('Commentaires types', { exact: true }).click();
    const nouveau = page.waitForEvent('popup');
    await page.getByRole('link', { name: 'Gérer les commentaires types dans un nouvel onglet' }).click();
    const bibliotheque = await nouveau;
    const commentaire = 'Développer les étapes du raisonnement.';
    await bibliotheque.getByRole('textbox', { name: 'Texte du commentaire' }).fill(commentaire);
    await bibliotheque.getByRole('button', { name: 'Ajouter le commentaire' }).click();
    await bibliotheque.getByText('Bibliothèque de commentaires mise à jour.').waitFor();
    await bibliotheque.waitForLoadState('load');
    await bibliotheque.close();
    await page.bringToFront();
    assert.equal(await cible.inputValue(), 'Observation précise.');
    await page.getByRole('button', { name: 'Insérer le commentaire 1' }).click();
    assert.equal(await cible.inputValue(), `Observation précise. ${commentaire}`);
    assert.equal(await cible.evaluate(element => element === document.activeElement), true);
    assert.match(await page.locator('[data-retours-etat]').innerText(), /non enregistrée/);
    await page.getByRole('button', { name: 'Enregistrer les retours' }).click();
    await page.locator('[data-retour-manquant]').first().waitFor();
    assert.equal(await page.locator('[data-retour-manquant]').evaluateAll(elements => elements.some(el => el.dataset.retourManquant === '1.1')), false);
    await page.getByRole('button', { name: 'Valider le bilan' }).click();
    await page.getByRole('link', { name: 'Aperçu élève', exact: true }).click();
    const restitution = await page.locator('main').innerText();
    assert.match(restitution, /Les points ont été comparés/);
    assert.match(restitution, /Développer les étapes du raisonnement/);
    assert.doesNotMatch(restitution, /Il a confronté|Commentaires types/);

    for (const vue of ['bilan', 'restitution']) {
      assert.equal((await page.goto(`${route}/${vue}`)).status(), 200);
      await page.evaluate(() => { window.print = () => { document.body.dataset.impressionDemandee = 'oui'; }; });
      await page.locator('[data-imprimer]').click();
      assert.equal(await page.locator('body').getAttribute('data-impression-demandee'), 'oui');
      await page.emulateMedia({ media: 'print' });
      assert.equal(await page.locator('[data-imprimer]').isVisible(), false);
      assert.equal(await page.locator('[data-visionneuse]').isVisible(), false);
      assert.equal(await page.locator('.site-header').isVisible(), false);
      assert.equal(await page.locator(`.${vue === 'bilan' ? 'bilan' : 'restitution'}-summary`).isVisible(), true);
      assert.match(await page.locator('main').innerText(), /Développer les étapes du raisonnement/);
      await page.emulateMedia({ media: 'screen' });
    }

    assert.equal((await page.goto(`${origine}/revue`)).status(), 200);
    const choix = page.locator('[data-comparer-copies] input[name="copies"]');
    for (let index = 0; index < 6; index += 1) await choix.nth(index).check();
    assert.equal(await choix.nth(6).isDisabled(), true);
    await page.getByRole('button', { name: 'Afficher la comparaison' }).click();
    const comparaisons = page.locator('[data-revue-copie]');
    assert.equal(await comparaisons.count(), 6);
    await page.getByRole('link', { name: 'Trier par Total' }).click();
    assert.equal(await page.locator('[data-revue-matrice] th[aria-sort="ascending"]').innerText().then(txt => txt.includes('Total')), true);
    assert.equal(await comparaisons.count(), 6);
    await page.getByRole('link', { name: 'Trier par Total' }).click();
    assert.match(await page.locator('[data-revue-matrice] th[aria-sort="descending"]').innerText(), /Total/);
    await page.setViewportSize({ width: 390, height: 844 });
    const dimensions = await page.evaluate(() => ({ largeur: document.documentElement.scrollWidth, ecran: document.documentElement.clientWidth,
      zones: [...document.querySelectorAll('*')]
        .map(element => [element, element.getBoundingClientRect().right])
        .filter(([element, rive]) => rive > window.innerWidth && getComputedStyle(element).display !== 'none')
        .slice(0, 12).map(([element, rive]) => ({ zone: element.className || element.tagName, rive,
          conteneur: element.parentElement.className || element.parentElement.tagName,
          masque: getComputedStyle(element.parentElement).overflowX })) }));
    assert.equal(dimensions.largeur, dimensions.ecran, JSON.stringify(dimensions));

    assert.equal((await page.goto(`${origine}/statistiques`)).status(), 200);
    await page.getByRole('heading', { name: 'Statistiques de classe' }).waitFor();
    await page.getByRole('heading', { name: 'Distribution des notes' }).waitFor();
    const lienCSV = page.getByRole('link', { name: 'Exporter les statistiques CSV' });
    const exportCSV = await page.request.get(new URL(await lienCSV.getAttribute('href'), origine).href);
    assert.match(exportCSV.headers()['content-type'], /^text\/csv/);
    assert.match(exportCSV.headers()['content-disposition'], /statistiques_classe\.csv/);
  } finally {
    await page.close();
  }
}

module.exports = { verifierArbitrageRetours };
