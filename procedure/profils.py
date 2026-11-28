#!/usr/bin/env python3
"""Transforme la grille de correction du professeur en profils de résultats sans identifiant.

Seul le fichier `envoi.json` peut être transmis à un service d'IA. Il ne contient que des codes de
résultat par critère du barème : ni nom, ni pseudonyme, ni note, ni texte, ni information
d'aménagement. Les élèves qui ont le même profil sont regroupés et l'ordre est mélangé.
La correspondance entre élèves et profils reste sur le poste du professeur (`correspondance_locale.json`).

Usage : python3 profils.py bareme.json grille.csv dossier_sortie
Format de la grille (CSV, séparateur « ; ») : une colonne `eleve`, puis une colonne par critère du barème.
Codes admis : A (acquis), P (partiel), N (non acquis), NT (non traité).
"""
import csv
import json
import os
import random
import re
import secrets
import sys
from pathlib import Path

CODES = {"A": "acquis", "P": "partiel", "N": "non acquis", "NT": "non traité"}
LIBELLE = re.compile(r"P\d{2,3}")


class ErreurGrille(ValueError):
    pass


def criteres_du_bareme(bareme):
    return [c["id"] for q in bareme["questions"] for c in q["criteres"]]


def lire_grille(chemin, bareme):
    attendus = criteres_du_bareme(bareme)
    with open(chemin, encoding="utf-8-sig", newline="") as f:
        lecteur = csv.reader(f, delimiter=";")
        entete = [h.strip() for h in next(lecteur)]
        if entete != ["eleve", *attendus]:
            raise ErreurGrille("Colonnes attendues : eleve, puis exactement les critères du barème, dans l'ordre")
        grille = {}
        for n, ligne in enumerate(lecteur, start=2):
            if not any(x.strip() for x in ligne):
                continue
            if len(ligne) != len(entete):
                raise ErreurGrille(f"Ligne {n} : nombre de colonnes incorrect")
            eleve, valeurs = ligne[0].strip(), [v.strip().upper() for v in ligne[1:]]
            if not eleve or eleve in grille:
                raise ErreurGrille(f"Ligne {n} : élève vide ou en double")
            if any(v not in CODES for v in valeurs):
                raise ErreurGrille(f"Ligne {n} : seuls les codes {', '.join(CODES)} sont admis")
            grille[eleve] = dict(zip(attendus, valeurs))
    if not grille:
        raise ErreurGrille("Grille vide")
    return grille


def construire(grille, criteres, graine=None):
    distincts = sorted({tuple(r[c] for c in criteres) for r in grille.values()})
    hasard = random.Random(graine if graine is not None else secrets.randbits(64))
    hasard.shuffle(distincts)
    libelles = {p: f"P{i + 1:02d}" for i, p in enumerate(distincts)}
    envoi = {"version": 1, "codes": CODES, "profils": [{"profil": libelles[p], "resultats": dict(zip(criteres, p))} for p in distincts]}
    correspondance = {e: libelles[tuple(r[c] for c in criteres)] for e, r in grille.items()}
    verifier_envoi(envoi, criteres)
    return envoi, correspondance


def verifier_envoi(envoi, criteres):
    """Porte de contrôle : rien d'autre que des codes de résultat ne peut sortir."""
    if set(envoi) != {"version", "codes", "profils"} or envoi["version"] != 1 or envoi["codes"] != CODES:
        raise ErreurGrille("Structure d'envoi inattendue")
    profils = envoi["profils"]
    if not isinstance(profils, list) or not profils:
        raise ErreurGrille("Aucun profil à envoyer")
    vus = set()
    for p in profils:
        if set(p) != {"profil", "resultats"} or not LIBELLE.fullmatch(str(p["profil"])) or p["profil"] in vus:
            raise ErreurGrille("Libellé de profil inattendu")
        vus.add(p["profil"])
        r = p["resultats"]
        if list(r) != list(criteres) or any(v not in CODES for v in r.values()):
            raise ErreurGrille("Résultats inattendus")


def ecrire_prive(chemin, contenu):
    fd = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(contenu, f, ensure_ascii=False, indent=1)


def main(bareme, grille, sortie):
    b = json.loads(Path(bareme).read_text(encoding="utf-8"))
    envoi, correspondance = construire(lire_grille(grille, b), criteres_du_bareme(b))
    d = Path(sortie)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    ecrire_prive(d / "envoi.json", envoi)
    ecrire_prive(d / "correspondance_locale.json", correspondance)
    print(f"{len(correspondance)} élèves, {len(envoi['profils'])} profils distincts. Seul envoi.json peut être transmis.")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
