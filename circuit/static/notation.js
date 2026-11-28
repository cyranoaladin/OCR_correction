'use strict';

function fractionDeNotation(brut) {
  const texte = brut.trim().replace(',', '.').replace(/(?<=\d)_(?=\d)/g, '');
  const quotient = /^([+-]?\d+)\s*\/\s*(\d+)$/.exec(texte);
  if (quotient) {
    const denominateur = BigInt(quotient[2]);
    return denominateur ? [BigInt(quotient[1]), denominateur] : null;
  }
  const decimal = /^([+-]?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:e([+-]?\d+))?$/i.exec(texte);
  if (!decimal) return null;
  const [, signe, entier = '', apresVirgule, decimalSeul, exposant = '0'] = decimal;
  const chiffres = apresVirgule ?? decimalSeul ?? '';
  const numerateur = BigInt(`${signe}${entier}${chiffres}`);
  if (!numerateur) return [0n, 1n];
  const echelle = Number(exposant) - chiffres.length;
  if (!Number.isSafeInteger(echelle) || Math.abs(echelle) > 1000) return null;
  return echelle >= 0 ? [numerateur * 10n ** BigInt(echelle), 1n] : [numerateur, 10n ** BigInt(-echelle)];
}

function validerPoints(brut, pas, maximum) {
  if (!brut.trim()) return { unites: null, erreur: null };
  const fraction = fractionDeNotation(brut);
  const unite = fractionDeNotation(pas);
  if (!fraction || !unite || unite[0] <= 0n) return { unites: null, erreur: 'nombre' };
  const numerateur = fraction[0] * unite[1];
  const denominateur = fraction[1] * unite[0];
  if (numerateur < 0n || numerateur > BigInt(maximum) * denominateur) return { unites: null, erreur: 'intervalle' };
  if (numerateur % denominateur) return { unites: null, erreur: 'pas' };
  return { unites: Number(numerateur / denominateur), erreur: null };
}

function installerNotation(formulaire) {
  const DELAI_SAUVEGARDE = 2000;
  const pas = Number(formulaire.dataset.step);
  const pasExact = formulaire.dataset.stepExact;
  const format = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 10, useGrouping: false });
  const champs = [...formulaire.querySelectorAll('[data-max-units]')].map(element => {
    const question = element.name.slice('points_'.length);
    return { element, question, maximum: Number(element.dataset.maxUnits),
      erreur: document.getElementById(`erreur-${question}`), commentaire: document.getElementById(`commentaire-${question}`) };
  });
  const compteur = formulaire.querySelector('[data-score-count]');
  const total = formulaire.querySelector('[data-score-total]');
  const annonce = formulaire.querySelector('[data-annonce-notation]');
  const restant = formulaire.querySelector('[data-restant]');
  const zeros = formulaire.querySelector('[data-zeros-notation]');
  const relire = formulaire.querySelector('[value="preparer_verrouillage"]');
  const enregistrer = formulaire.querySelector('[value="enregistrer"]');
  const choixQuestion = formulaire.querySelector('[data-choix-question]');
  const contextes = [...formulaire.querySelectorAll('[data-appui-question]')];
  const alerte = formulaire.querySelector('[data-alerte-brouillon]');
  const lecture = formulaire.querySelector('[data-relecture-brouillon]');
  const statut = document.querySelector('[data-brouillon-etat]');
  const revision = formulaire.elements.namedItem('revision');
  const csrf = formulaire.elements.namedItem('csrf');
  let minuteurAnnonce;
  let minuteurSauvegarde;
  let dernierChangement = 0;
  let enCours = false;
  let enEchec = false;
  let conflit = statut.dataset.brouillonModifie === 'true';
  let brouillonEnregistre = conflit ? null : JSON.stringify(instantane());
  let messageEnregistre = statut.textContent.trim();
  let demande;
  let aRenseigner = [];
  let erreursServeur = new Map();

  function instantane() {
    return {
      points: Object.fromEntries(champs.map(({ question, element }) => [question, element.value])),
      commentaires: Object.fromEntries(champs.map(({ question, commentaire }) => [question, commentaire.value])),
    };
  }

  function nonEnregistre() {
    return JSON.stringify(instantane()) !== brouillonEnregistre;
  }

  function avertir(evenement) {
    evenement.preventDefault();
    evenement.returnValue = true;
  }

  function actualiserStatut() {
    const sale = nonEnregistre();
    const message = conflit ? 'Saisie non enregistrée' : enCours ? 'Enregistrement du brouillon…'
      : sale ? 'Saisie non enregistrée' : messageEnregistre;
    if (statut.textContent !== message) statut.textContent = message;
    statut.classList.toggle('status-warning', sale || enCours);
    if (sale || enCours) window.addEventListener('beforeunload', avertir);
    else window.removeEventListener('beforeunload', avertir);
  }

  function messageErreur(erreur, maximum) {
    if (erreur === 'nombre') return 'Saisissez un nombre, par exemple 1,25.';
    if (erreur === 'intervalle') return `Saisissez de 0 à ${format.format(maximum * pas)}.`;
    if (erreur === 'pas') return `Utilisez un pas de ${format.format(pas)} point.`;
    return '';
  }

  function actualiserCalcul(annoncer = false) {
    let somme = 0;
    aRenseigner = [];
    for (const champ of champs) {
      const { element, maximum, question, erreur } = champ;
      const resultat = validerPoints(element.value, pasExact, maximum);
      const retour = erreursServeur.get(question);
      const message = retour?.brut === element.value ? retour.message : messageErreur(resultat.erreur, maximum);
      if (message || resultat.unites === null) aRenseigner.push(element);
      else somme += resultat.unites;
      if (erreur.textContent !== message) erreur.textContent = message;
      erreur.hidden = !message;
      if (message) element.setAttribute('aria-invalid', 'true');
      else element.removeAttribute('aria-invalid');
      element.setAttribute('aria-describedby', `max-${question}${message ? ` ${erreur.id}` : ''}`);
    }
    const manque = aRenseigner.length;
    const renseignes = champs.length - manque;
    compteur.textContent = String(renseignes);
    total.textContent = format.format(somme * pas);
    restant.textContent = manque ? `${manque} ${manque === 1 ? 'question à renseigner ou corriger' : 'questions à renseigner ou corriger'}` : '';
    restant.hidden = !manque;
    relire.setAttribute('aria-disabled', String(Boolean(manque || conflit)));
    enregistrer.setAttribute('aria-disabled', String(conflit));
    zeros.disabled = !champs.some(({ element }) => !element.value.trim());
    if (annoncer) {
      clearTimeout(minuteurAnnonce);
      minuteurAnnonce = setTimeout(() => {
        annonce.textContent = `${renseignes} sur ${champs.length} questions renseignées. Total ${total.textContent}.`;
      }, 800);
    }
  }

  function afficherAlerte(message, montrerLecture = false) {
    alerte.querySelector('[data-alerte-brouillon-texte]').textContent = message;
    alerte.hidden = !message;
    lecture.hidden = !montrerLecture;
  }

  function planifier() {
    clearTimeout(minuteurSauvegarde);
    if (enCours || enEchec || conflit || demande || !nonEnregistre()) return;
    minuteurSauvegarde = setTimeout(sauver, Math.max(0, dernierChangement + DELAI_SAUVEGARDE - performance.now()));
  }

  async function sauver() {
    const saisie = instantane();
    enCours = true;
    actualiserStatut();
    let acquitte = false;
    try {
      const reponse = await fetch(formulaire.dataset.brouillonUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Circuit-CSRF': csrf.value },
        body: JSON.stringify({ ...saisie, revision: revision.value }),
      });
      if (reponse.status === 409) {
        const erreur = await reponse.json();
        conflit = true;
        if (erreur.url_courante) lecture.href = erreur.url_courante;
        afficherAlerte(erreur.message, true);
      } else {
        if (!reponse.ok) throw new Error('Sauvegarde refusée');
        const recu = await reponse.json();
        if (!/^[a-f0-9]{64}$/.test(recu.revision)) throw new Error('Révision absente');
        revision.value = recu.revision;
        brouillonEnregistre = JSON.stringify(saisie);
        messageEnregistre = recu.heure_enregistrement ? `Brouillon enregistré à ${recu.heure_enregistrement}` : 'Brouillon enregistré';
        erreursServeur = new Map(Object.entries(recu.erreurs).map(([question, message]) => [question, { message, brut: saisie.points[question] }]));
        afficherAlerte('');
        acquitte = true;
      }
    } catch {
      enEchec = true;
      afficherAlerte('Sauvegarde interrompue. Votre saisie est visible. Réessayez avec « Enregistrer le brouillon ».');
    } finally {
      enCours = false;
      actualiserCalcul();
      actualiserStatut();
      const bouton = demande;
      demande = null;
      formulaire.removeAttribute('aria-busy');
      if (bouton && acquitte) {
        formulaire.requestSubmit(bouton);
      } else {
        planifier();
      }
    }
  }

  function modifier() {
    dernierChangement = performance.now();
    enEchec = false;
    actualiserCalcul(true);
    actualiserStatut();
    planifier();
  }

  formulaire.addEventListener('submit', evenement => {
    const bouton = evenement.submitter ?? enregistrer;
    if (conflit || demande || (bouton === relire && aRenseigner.length)) {
      evenement.preventDefault();
      if (!conflit && !demande) {
        aRenseigner[0].focus();
        planifier();
      }
      return;
    }
    clearTimeout(minuteurSauvegarde);
    if (enCours) {
      evenement.preventDefault();
      demande = bouton;
      formulaire.setAttribute('aria-busy', 'true');
      return;
    }
    window.removeEventListener('beforeunload', avertir);
  });

  function ajusterCommentaire(commentaire) {
    if (!commentaire) return;
    commentaire.style.height = 'auto';
    commentaire.style.height = `${commentaire.scrollHeight}px`;
  }

  function montrerAppui(question) {
    choixQuestion.value = question;
    for (const contexte of contextes) {
      contexte.hidden = contexte.dataset.appuiQuestion !== question;
      if (!contexte.hidden) {
        const bareme = contexte.querySelector('[data-bareme-question]');
        if (bareme) bareme.open = true;
        ajusterCommentaire(contexte.querySelector('textarea'));
      }
    }
  }

  choixQuestion.closest('label').hidden = false;
  choixQuestion.addEventListener('change', () => montrerAppui(choixQuestion.value));
  for (const type of ['circuit:question', 'circuit:restaurer-question']) {
    document.addEventListener(type, evenement => montrerAppui(evenement.detail.question));
  }
  const active = document.activeElement.closest('[data-question-circuit]') ?? document.querySelector('.question-active');
  montrerAppui(active?.dataset.questionCircuit ?? champs[0].question);

  formulaire.addEventListener('input', evenement => {
    if (!evenement.target.matches('[data-max-units], textarea[name^="commentaire_"]')) return;
    if (evenement.target.matches('textarea')) ajusterCommentaire(evenement.target);
    modifier();
  });
  formulaire.addEventListener('keydown', evenement => {
    if (evenement.isComposing || evenement.altKey || evenement.ctrlKey || evenement.metaKey) return;
    const index = champs.findIndex(({ element }) => element === evenement.target);
    if (index < 0) return;
    if (evenement.key === 'Enter') {
      evenement.preventDefault();
      (champs[index + 1]?.element ?? relire).focus();
    } else if (evenement.key === 'ArrowUp' || evenement.key === 'ArrowDown') {
      evenement.preventDefault();
      const { element, maximum } = champs[index];
      const { unites, erreur } = validerPoints(element.value, pasExact, maximum);
      if (erreur) return;
      const suivant = Math.max(0, Math.min(maximum, (unites ?? 0) + (evenement.key === 'ArrowUp' ? 1 : -1)));
      const decimale = format.format(suivant * pas);
      const [numerateur, denominateur] = fractionDeNotation(pasExact);
      element.value = validerPoints(decimale, pasExact, maximum).unites === suivant
        ? decimale : `${BigInt(suivant) * numerateur}/${denominateur}`;
      modifier();
    }
  });
  zeros.hidden = false;
  zeros.addEventListener('click', () => {
    const vides = champs.filter(({ element }) => !element.value.trim());
    if (!vides.length || !window.confirm(`Mettre 0 aux questions vides (${vides.length}) ?`)) return;
    for (const { element } of vides) element.value = '0';
    modifier();
  });
  window.addEventListener('pageshow', actualiserStatut);
  actualiserCalcul();
  actualiserStatut();
}

if (typeof module !== 'undefined') module.exports = { validerPoints };
if (typeof document !== 'undefined') {
  const formulaire = document.querySelector('[data-grade-form][data-brouillon-url]');
  if (formulaire) installerNotation(formulaire);
}
