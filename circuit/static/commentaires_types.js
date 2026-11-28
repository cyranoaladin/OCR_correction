'use strict';

function canalCommentaires(url) {
  if (typeof BroadcastChannel !== 'function') return null;
  return new BroadcastChannel(`commentaires-types:${new URL(url, window.location.href).pathname}`);
}

const bibliothequeActualisee = document.querySelector('[data-bibliotheque-actualisee]');
if (bibliothequeActualisee) {
  const canal = canalCommentaires(bibliothequeActualisee.dataset.bibliothequeActualisee);
  canal?.postMessage('actualisee');
  canal?.close();
}

for (const panneau of document.querySelectorAll('[data-insertion-commentaires]')) {
  const formulaire = panneau.closest('form[data-editer-retours]');
  const gestion = panneau.closest('[data-commentaires-types]').querySelector('[data-gerer-commentaires]');
  const destination = panneau.querySelector('[data-destination-commentaire]');
  const liste = panneau.querySelector('[data-liste-commentaires]');
  const modele = panneau.querySelector('[data-modele-commentaire]');
  let lignes = [...liste.querySelectorAll('[data-commentaire-type]')];
  const statut = panneau.querySelector('[data-commentaire-etat]');
  const vide = panneau.querySelector('[data-commentaires-vides]');
  const canal = canalCommentaires(panneau.dataset.actualisation);
  let gestionConsultee = false;
  let actualisationEnCours = false;
  let actualisationDemandee = false;

  function afficherCommentaires() {
    const question = destination.selectedOptions[0].dataset.question;
    for (const ligne of lignes) {
      const conditions = ligne.dataset.questions;
      ligne.hidden = Boolean(conditions && !conditions.split(' ').includes(question));
    }
    vide.hidden = lignes.some(ligne => !ligne.hidden);
  }

  function fabriquerLigne(commentaire, index) {
    const ligne = modele.content.firstElementChild.cloneNode(true);
    const texte = ligne.querySelector('[data-texte-commentaire]');
    const bouton = ligne.querySelector('[data-inserer-commentaire]');
    const numero = index + 1;
    ligne.dataset.identifiant = commentaire.id;
    ligne.dataset.questions = (commentaire.questions || []).join(' ');
    texte.id = `commentaire-type-${numero}`;
    texte.textContent = commentaire.texte;
    bouton.dataset.insererCommentaire = commentaire.texte;
    bouton.setAttribute('aria-label', `Insérer le commentaire ${numero}`);
    bouton.setAttribute('aria-describedby', texte.id);
    return ligne;
  }

  async function actualiserCommentaires() {
    if (actualisationEnCours) {
      actualisationDemandee = true;
      return;
    }
    actualisationEnCours = true;
    try {
      const reponse = await fetch(panneau.dataset.actualisation, { mode: 'same-origin', cache: 'no-store' });
      if (!reponse.ok) throw new Error('Bibliothèque indisponible.');
      const { revision, commentaires } = await reponse.json();
      if (revision === panneau.dataset.revision) return;
      const actif = document.activeElement?.closest('[data-commentaire-type]');
      lignes = commentaires.map(fabriquerLigne);
      liste.replaceChildren(...lignes);
      panneau.dataset.revision = revision;
      afficherCommentaires();
      if (actif) {
        const meme = lignes.find(ligne => !ligne.hidden && ligne.dataset.identifiant === actif.dataset.identifiant);
        (meme?.querySelector('[data-inserer-commentaire]') || destination).focus({ preventScroll: true });
      }
      statut.textContent = 'Bibliothèque de commentaires actualisée.';
    } catch {
      statut.textContent = 'Les commentaires n’ont pas pu être actualisés.';
    } finally {
      actualisationEnCours = false;
      if (actualisationDemandee) {
        actualisationDemandee = false;
        void actualiserCommentaires();
      }
    }
  }

  gestion.addEventListener('click', () => { gestionConsultee = true; });
  function retourEdition() {
    if (gestionConsultee && document.visibilityState === 'visible') void actualiserCommentaires();
  }
  window.addEventListener('focus', retourEdition);
  document.addEventListener('visibilitychange', retourEdition);
  panneau.querySelector('[data-actualiser-commentaires]').addEventListener('click', actualiserCommentaires);
  canal?.addEventListener('message', event => {
    if (event.data === 'actualisee') void actualiserCommentaires();
  });

  destination.addEventListener('change', afficherCommentaires);
  formulaire.addEventListener('focusin', event => {
    if (event.target.matches('textarea[id]') && [...destination.options].some(option => option.value === event.target.id)) {
      destination.value = event.target.id;
      afficherCommentaires();
    }
  });
  panneau.addEventListener('click', event => {
    const bouton = event.target.closest('[data-inserer-commentaire]');
    if (!bouton || bouton.closest('[data-commentaire-type]').hidden) return;
    const champ = document.getElementById(destination.value);
    if (!champ || champ.form !== formulaire) return;
    const { selectionStart, selectionEnd, value } = champ;
    const avant = selectionStart > 0 && !/\s$/.test(value.slice(0, selectionStart)) ? ' ' : '';
    const apres = selectionEnd < value.length && !/^\s/.test(value.slice(selectionEnd)) ? ' ' : '';
    champ.setRangeText(`${avant}${bouton.dataset.insererCommentaire}${apres}`, selectionStart, selectionEnd, 'end');
    champ.dispatchEvent(new Event('input', { bubbles: true }));
    champ.focus();
    statut.textContent = `Commentaire inséré dans ${destination.selectedOptions[0].textContent.trim()}.`;
  });
  afficherCommentaires();
  panneau.hidden = false;
}
