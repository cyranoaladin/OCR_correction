'use strict';

(() => {
  const evaluation = document.body.dataset.repriseEvaluation;
  if (!/^[0-9a-f]{64}$/.test(evaluation || '')) {
    return;
  }
  const cle = `circuit:reprise:v1:${evaluation}`;

  function lire() {
    try {
      return JSON.parse(localStorage.getItem(cle)) || {};
    } catch {
      return {};
    }
  }

  function conserver(changements) {
    const { copie, file, reperes } = { ...lire(), ...changements };
    try {
      localStorage.setItem(cle, JSON.stringify({ copie, file, reperes }));
    } catch {
      // La navigation et la sauvegarde de la note restent disponibles sans stockage navigateur.
    }
  }

  const tableau = document.querySelector('[data-tableau-reprise]');
  if (tableau) {
    const precedent = lire();
    const file = tableau.dataset.fileActive;
    const filtres = [...document.querySelectorAll('[data-code-file]')].map(lien => lien.dataset.codeFile);
    if (tableau.dataset.restaurerFile === 'true' && precedent.file !== 'toutes' && filtres.includes(precedent.file)) {
      const destination = new URL(window.location.href);
      destination.searchParams.set('etat', precedent.file);
      window.location.replace(destination);
      return;
    }
    if (file) {
      conserver({ file });
    }
    const reprendre = tableau.querySelector('[data-reprendre-copie]');
    if (tableau.dataset.codesReprise.split(' ').includes(precedent.copie) && /^[A-Za-z0-9_-]{1,16}$/.test(precedent.copie)) {
      reprendre.href = reprendre.getAttribute('href').replace('MODELE_REPRISE', encodeURIComponent(precedent.copie));
      reprendre.textContent = `Reprendre la copie ${precedent.copie}`;
      reprendre.hidden = false;
    }
  }

  const navigation = document.querySelector('[data-poste-copie]');
  if (navigation) {
    const copie = navigation.dataset.posteCopie;
    const repere = reperesDe(copie);
    conserver({ copie, file: navigation.dataset.fileActive || lire().file || 'toutes' });

    const visionneuse = document.querySelector('[data-visionneuse]');
    const page = visionneuse?.querySelector('[data-page-select]');
    const zoom = visionneuse?.querySelector('[data-zoom-select]');
    restaurerChoix(page, repere.page);
    restaurerChoix(zoom, repere.zoom);
    if (questionVisible(repere.question)) {
      document.dispatchEvent(new CustomEvent('circuit:restaurer-question', { detail: { question: repere.question } }));
    }

    function conserverRepere(changement = {}) {
      const reperes = lire().reperes;
      const repereCourant = { ...reperesDe(copie), page: page?.value, zoom: zoom?.value, ...changement };
      conserver({ reperes: { ...reperes, [copie]: repereCourant } });
    }

    page?.addEventListener('change', () => conserverRepere());
    zoom?.addEventListener('change', () => conserverRepere());
    document.addEventListener('circuit:question', (event) => {
      const question = event.detail?.question;
      if (questionVisible(question)) {
        conserverRepere({ question });
      }
    });
  }

  function reperesDe(copie) {
    const reperes = lire().reperes;
    return reperes && Object.hasOwn(reperes, copie) ? reperes[copie] || {} : {};
  }

  function restaurerChoix(selecteur, valeur) {
    if (selecteur && [...selecteur.options].some(option => option.value === valeur)) {
      selecteur.value = valeur;
      selecteur.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }

  function questionVisible(question) {
    return typeof question === 'string' && [...document.querySelectorAll('[data-question-circuit]')]
      .some(element => element.dataset.questionCircuit === question);
  }

  const formulaire = document.querySelector('[data-editer-retours]');
  const statut = document.querySelector('[data-retours-etat]');
  if (formulaire && statut) {
    const champs = [...formulaire.querySelectorAll('textarea')];
    const initial = statut.textContent;
    const saisieRefusee = statut.dataset.brouillonModifie === 'true';
    const avertir = event => {
      event.preventDefault();
      event.returnValue = true;
    };

    function indiquerModification() {
      const modifie = saisieRefusee || champs.some(champ => champ.value !== champ.defaultValue);
      const message = modifie ? 'Saisie non enregistrée' : initial;
      if (statut.textContent !== message) {
        statut.textContent = message;
      }
      statut.classList.toggle('status-warning', modifie);
      if (modifie) {
        window.addEventListener('beforeunload', avertir);
      } else {
        window.removeEventListener('beforeunload', avertir);
      }
    }

    formulaire.addEventListener('input', indiquerModification);
    formulaire.addEventListener('submit', () => window.removeEventListener('beforeunload', avertir));
    window.addEventListener('pageshow', indiquerModification);
    indiquerModification();
  }
})();
