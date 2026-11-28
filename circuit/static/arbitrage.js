'use strict';

for (const titre of document.querySelectorAll('[data-raccourcis-arbitrage]')) {
  const question = titre.closest('[data-arbitrage-question]');
  const formulaire = question.querySelector('.decision-form');
  const motif = formulaire.elements.namedItem('motif');
  const motifs = formulaire.querySelector('[data-motif-arbitrage]');
  formulaire.querySelector('[data-motifs-arbitrage]').hidden = false;
  motifs.addEventListener('change', () => {
    if (motifs.value) {
      motif.value = motifs.value;
      motif.focus();
      motif.setSelectionRange(motif.value.length, motif.value.length);
      motifs.value = '';
    }
  });
  titre.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.target !== titre || event.repeat || event.isComposing
        || event.altKey || event.ctrlKey || event.metaKey) {
      return;
    }
    const action = { a: 'accepter', r: 'refuser' }[event.key.toLowerCase()];
    const bouton = action && formulaire.querySelector(`input[name="decision"][value="${action}"]`);
    if (bouton && !bouton.disabled) {
      event.preventDefault();
      bouton.checked = true;
      formulaire.querySelector('[data-continuer-arbitrage]').value = 'oui';
      motif.focus();
    }
  });
}

if (window.location.hash === '#decision-suivante') {
  document.getElementById('decision-suivante')?.focus();
}
