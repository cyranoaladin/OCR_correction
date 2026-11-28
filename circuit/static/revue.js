'use strict';

for (const formulaire of document.querySelectorAll('[data-comparer-copies]')) {
  const champs = [...formulaire.querySelectorAll('input[name="copies"]')];
  const compteur = formulaire.querySelector('[data-compteur-comparaison]');
  function signalerSelection() {
    const total = champs.filter(champ => champ.checked).length;
    compteur.textContent = `${total} ${total === 1 ? 'copie sélectionnée' : 'copies sélectionnées'}. Choisissez de deux à six copies.`;
    for (const champ of champs) {
      champ.disabled = total >= 6 && !champ.checked;
    }
  }
  formulaire.addEventListener('change', signalerSelection);
  window.addEventListener('pageshow', signalerSelection);
  signalerSelection();
}
