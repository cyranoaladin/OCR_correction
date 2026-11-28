import { deepEqual, equal } from 'node:assert/strict';
import { test } from 'node:test';
import { jargonVisible, ponctuation, verifierTypographie, verifierVocabulaire } from '../typographie.mjs';

test('la ponctuation française utilise des espaces insécables dans les textes de l’interface', () => {
  equal(ponctuation('État : « prêt » !'), 'État : « prêt » !');
  equal(ponctuation('Vérifier? État: le corrigé!'), 'Vérifier ? État : le corrigé !');
  equal(ponctuation('https://exemple.test/?page=1'), 'https://exemple.test/?page=1');
  equal(ponctuation('0,75 points, 1,5 points, 2 points, 0 questions revalorisées'),
    '0,75 point, 1,5 point, 2 points, 0 question revalorisée');
  deepEqual(verifierTypographie(), []);
});

test('le jargon reste permis dans le contenu des détails repliés et dans le code', () => {
  const source = `<section>
    <details><summary>Détails techniques</summary><p>Prévol · Réserve · Tâche {job.id}</p></details>
    <details open={false}><summary>Référence</summary><p>Prévol</p></details>
    <code>{'Issue distante inconnue'}</code>
  </section>`;
  deepEqual(jargonVisible(source, 'exemple.tsx'), []);
});

test('le jargon exposé est repéré dans le texte, les libellés et les états affichés', () => {
  const source = `const etat = 'Issue distante inconnue';
    const liste = <>
      <details><summary>Prévol</summary></details>
      <details open><p>Réserve</p></details>
      <button aria-label="Prévol">Ouvrir</button>
      <p>Tâche #{job.id}</p>
      <p>{\`Tâche \${job.id}\`}</p>
      <p>Difficulté de la tâche</p>
    </>;`;
  deepEqual(jargonVisible(source, 'exemple.tsx'), [1, 3, 4, 5, 6, 7].map(ligne => `exemple.tsx:${ligne}`));
});

test('les sources de l’Atelier ne présentent pas ces termes techniques au premier niveau', () => {
  deepEqual(verifierVocabulaire(), []);
});
