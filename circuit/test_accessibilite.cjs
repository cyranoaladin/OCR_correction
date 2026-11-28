const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const { contraste } = require('../frontend/tests/contraste.cjs');

const frontend = createRequire(path.join(__dirname, '../frontend/package.json'));
const axe = frontend('axe-core');
const vues = [
  ['liste', '/'], ['copie', '/copie/D01'], ['arbitrage', '/copie/D03/arbitrage'], ['bilan', '/copie/D04/bilan'],
];
const formats = [{ width: 1366, height: 768 }, { width: 1440, height: 900 }];

async function verifierAccessibilite(navigateur, origine) {
  const erreurs = [];
  const dossier = process.env.CIRCUIT_CAPTURES_A11Y;
  if (dossier) fs.mkdirSync(dossier, { recursive: true });
  const environnements = formats.map(format => ({ format, colorScheme: 'light' }));
  environnements.push({ format: formats[1], colorScheme: 'dark' });
  for (const { format, colorScheme } of environnements) {
    const page = await navigateur.newPage({ viewport: format, colorScheme });
    try {
      for (const [nom, adresse] of vues) {
        const reponse = await page.goto(origine + adresse);
        assert.equal(reponse.status(), 200, adresse);
        await page.evaluate(axe.source);
        const infractions = await page.evaluate(async () => (await window.axe.run({
          runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'] },
        })).violations.map(({ id, nodes }) => [id, nodes.map(node => node.target)]));
        if (infractions.length) erreurs.push([nom, format.width, colorScheme, infractions]);
        if (nom === 'liste') {
          const etats = ['verification_disponible', 'bilan_a_relire'];
          for (const etat of etats) {
            const pastille = page.locator(`[data-status="${etat}"]`).first();
            assert.ok(await pastille.isVisible(), `La démo doit présenter l’état ${etat}.`);
            const couleurs = await pastille.evaluate(el => {
              const style = getComputedStyle(el);
              return [style.backgroundColor, style.color];
            });
            const mesure = contraste(...couleurs);
            if (mesure < 4.5) erreurs.push([`pastille ${etat}`, format.width, colorScheme, mesure.toFixed(2)]);
          }
        }
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), nom);
        if (dossier) {
          const theme = colorScheme === 'dark' ? '-sombre' : '';
          await page.screenshot({ path: path.join(dossier, `${nom}${theme}-${format.width}x${format.height}.png`) });
        }
      }
      await page.goto(origine + '/copie/D01');
      if (format.width === 1366) {
        const disposition = await page.evaluate(() => ({
          finLigne: document.querySelector('[data-question-circuit="2.1"]').getBoundingClientRect().bottom,
          debutPied: document.querySelector('.poste-actions-notation').getBoundingClientRect().top,
        }));
        assert.ok(disposition.finLigne <= disposition.debutPied, `La ligne 2.1 est recouverte : ${JSON.stringify(disposition)}.`);
      }
      const couleurs = await page.evaluate(() => {
        const champ = getComputedStyle(document.querySelector('input[data-max-units]'));
        const bouton = getComputedStyle(document.querySelector('button[value="enregistrer"]'));
        const bandeau = getComputedStyle(document.querySelector('.site-header'));
        const lien = document.querySelector('.site-name');
        lien.focus();
        const focus = getComputedStyle(lien);
        return { champ: [champ.backgroundColor, champ.borderTopColor],
          bouton: [bouton.backgroundColor, bouton.borderTopColor],
          focus: focus.outlineStyle === 'none' ? [] : [bandeau.backgroundColor, focus.outlineColor] };
      });
      for (const [element, paire] of Object.entries(couleurs)) {
        const mesure = paire.length ? contraste(...paire) : 0;
        if (mesure < 3) erreurs.push([`contraste ${element}`, format.width, colorScheme, mesure]);
      }
      if (dossier && format.width === 1440) {
        await page.screenshot({ path: path.join(dossier, `focus-circuit-${colorScheme}-${format.width}x${format.height}.png`) });
      }
    } finally {
      await page.close();
    }
  }
  assert.deepEqual(erreurs, [], JSON.stringify(erreurs));
}

module.exports = { verifierAccessibilite };
