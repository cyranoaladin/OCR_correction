(() => {
  const recherche = document.querySelector('[data-recherche-locale]');
  if (!recherche) return;

  const champ = recherche.querySelector('input[type="search"]');
  const effacer = recherche.querySelector('[data-effacer-recherche]');
  const resultats = document.querySelector('[data-tableau-copies]');
  const compteur = resultats.querySelector('[data-compteur-copies]');
  const tableau = resultats.querySelector('table');
  const vide = resultats.querySelector('[data-recherche-vide]');
  const total = Number(compteur.dataset.total);

  function normaliser(texte) {
    return texte.toLowerCase().normalize('NFKD').replace(/\p{M}/gu, '')
      .replaceAll('œ', 'oe').replaceAll('æ', 'ae').replace(/[’']/g, ' ');
  }

  const lignes = [...tableau.querySelectorAll('[data-copie-ligne]')].map(ligne => ({
    ligne,
    cible: normaliser(`${ligne.dataset.copieLigne} ${ligne.querySelector('.copy-student').textContent}`)
  }));
  const texteInitial = compteur.textContent.trim();

  function filtrer() {
    const mots = normaliser(champ.value).trim().split(/\s+/).filter(Boolean);
    let visibles = 0;
    for (const { ligne, cible } of lignes) {
      const affichee = mots.every(mot => cible.includes(mot));
      ligne.hidden = !affichee;
      if (affichee) visibles++;
    }
    tableau.hidden = visibles === 0;
    vide.hidden = visibles !== 0;
    effacer.hidden = !champ.value;
    compteur.textContent = mots.length
      ? `${visibles} sur ${total} ${total === 1 ? 'copie' : 'copies'}`
      : texteInitial;
  }

  function vider() {
    champ.value = '';
    filtrer();
    champ.focus();
  }

  champ.addEventListener('input', filtrer);
  champ.addEventListener('keydown', event => {
    if (event.key === 'Escape' && champ.value) {
      event.preventDefault();
      vider();
    }
  });
  effacer.addEventListener('click', vider);
  recherche.hidden = false;
})();
