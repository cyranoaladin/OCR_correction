"""Bibliothèque de commentaires propres à une évaluation du professeur."""

import hashlib
import json
import os
import re
import stat
from uuid import uuid4

from journal import Refus, ecriture_atomique


TAILLE_MAX = 32 * 1024
NOMBRE_MAX = 80
TEXTE_MAX = 1500
IDENTIFIANT = re.compile(r"[A-Za-z0-9_-]{1,64}")
MESSAGE_ILLISIBLE = "La bibliothèque de commentaires est illisible."


def _fichier(circuit):
    prive = circuit.base / "prive"
    if prive.is_symlink():
        raise Refus(MESSAGE_ILLISIBLE)
    return prive / "commentaires_types.json"


def _lire(circuit, fichier):
    try:
        with os.fdopen(os.open(fichier, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as flux:
            if not stat.S_ISREG(os.fstat(flux.fileno()).st_mode):
                raise ValueError
            brut = flux.read(TAILLE_MAX + 1)
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError) as erreur:
        raise Refus(MESSAGE_ILLISIBLE) from erreur
    try:
        if len(brut) > TAILLE_MAX:
            raise ValueError
        contenus = json.loads(brut)
        if not isinstance(contenus, list) or len(contenus) > NOMBRE_MAX:
            raise ValueError
        identifiants = set()
        for ligne in contenus:
            if not isinstance(ligne, dict) or set(ligne) - {"id", "texte", "questions"}:
                raise ValueError
            identifiant = ligne["id"]
            texte = ligne["texte"]
            questions = ligne.get("questions", [])
            if (not isinstance(identifiant, str) or not IDENTIFIANT.fullmatch(identifiant) or identifiant in identifiants
                    or not isinstance(texte, str) or not texte.strip() or len(texte) > TEXTE_MAX
                    or not isinstance(questions, list) or not all(isinstance(q, str) and q in circuit.questions for q in questions)
                    or len(questions) != len(set(questions))):
                raise ValueError
            texte.encode("utf-8")
            identifiants.add(identifiant)
    except (ValueError, KeyError, UnicodeError, RecursionError) as erreur:
        raise Refus(MESSAGE_ILLISIBLE) from erreur
    return contenus, brut


def _revision(brut):
    return hashlib.sha256(brut or b"").hexdigest()


def lire_commentaires(circuit):
    fichier = _fichier(circuit)
    with circuit._verrou_lecture():
        commentaires, brut = _lire(circuit, fichier)
    return commentaires, _revision(brut)


def modifier_commentaires(circuit, *, revision, action, identifiant, texte, questions):
    if action not in {"ajouter", "modifier", "supprimer"}:
        raise Refus("Action inconnue dans la bibliothèque.")
    fichier = _fichier(circuit)
    with circuit._verrou():
        actuels, brut = _lire(circuit, fichier)
        if _revision(brut) != revision:
            raise Refus("La bibliothèque a changé dans un autre onglet. Relisez la version actuelle.")
        enregistrements = {ligne["id"]: ligne for ligne in actuels}
        if action != "ajouter" and identifiant not in enregistrements:
            raise Refus("Ce commentaire n’existe plus.")
        if action == "supprimer":
            del enregistrements[identifiant]
        else:
            texte = texte.replace("\r\n", "\n").replace("\r", "\n").strip()
            if not texte or len(texte) > TEXTE_MAX:
                raise Refus(f"Saisissez un commentaire de 1 à {TEXTE_MAX} caractères.")
            if len(questions) != len(set(questions)) or not set(questions) <= circuit.questions.keys():
                raise Refus("Sélectionnez les questions du barème auxquelles ce commentaire s’applique.")
            cle = uuid4().hex if action == "ajouter" else identifiant
            enregistrements[cle] = {"id": cle, "texte": texte, **({"questions": questions} if questions else {})}
        donnees = json.dumps(list(enregistrements.values()), ensure_ascii=False, indent=2).encode("utf-8")
        if len(enregistrements) > NOMBRE_MAX or len(donnees) > TAILLE_MAX:
            raise Refus("La bibliothèque est pleine. Supprimez un commentaire pour libérer de la place.")
        try:
            ecriture_atomique(fichier, donnees, version_attendue=brut)
        except OSError as erreur:
            raise Refus("Impossible d’enregistrer la bibliothèque de commentaires.") from erreur
