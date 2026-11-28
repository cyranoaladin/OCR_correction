#!/usr/bin/env python3
"""Créer une évaluation autonome à partir de son barème."""

import argparse
import json
import os
from fractions import Fraction
from pathlib import Path
from uuid import UUID, uuid4

from modele import Refus


REFERENCES = "00_references"
BAREME = "bareme_valide.json"
IDENTITE = "circuit_evaluation.json"


def lire_identite(base):
    fichier = Path(base) / REFERENCES / IDENTITE
    try:
        identite = json.loads(fichier.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if fichier.is_symlink():
            raise Refus("Fichier d’identité de l’évaluation introuvable.") from None
        return None
    except (OSError, ValueError, RecursionError) as erreur:
        raise Refus("Fichier d’identité de l’évaluation illisible.") from erreur

    if (
        not isinstance(identite, dict)
        or identite.keys() != {"version", "evaluation_id"}
        or type(identite["version"]) is not int
        or identite["version"] != 1
    ):
        raise Refus("Format d’identité de l’évaluation invalide.")
    code = identite["evaluation_id"]
    try:
        valide = isinstance(code, str) and len(code) == 32 and UUID(code).hex == code
    except ValueError:
        valide = False
    if not valide:
        raise Refus("Identifiant du fichier d’identité de l’évaluation invalide.")
    return identite


def _maximum(element, ids, nature, *, minimum):
    if not isinstance(element, dict):
        raise Refus(f"Entrée de barème invalide pour {nature}.")
    code, maximum = element.get("id"), element.get("max_unites")
    if not isinstance(code, str) or not code or code != code.strip() or "/" in code or code in ids:
        raise Refus(f"Identifiant absent, invalide ou dupliqué pour {nature}.")
    if type(maximum) is not int or maximum < minimum:
        raise Refus(f"Maximum en unités entières invalide pour {nature} {code}.")
    ids.add(code)
    return maximum


def valider_bareme(bareme):
    if not isinstance(bareme, dict):
        raise Refus("Le barème doit être un objet JSON.")
    try:
        pas = Fraction(str(bareme.get("unite_en_points")))
    except (ValueError, ZeroDivisionError) as erreur:
        raise Refus("Le pas du barème doit être un nombre strictement positif.") from erreur
    if pas <= 0:
        raise Refus("Le pas du barème doit être un nombre strictement positif.")
    if pas % Fraction(1, 4):
        raise Refus("Le pas du barème doit être un multiple d’un quart de point.")

    questions = bareme.get("questions")
    if not isinstance(questions, list) or not questions:
        raise Refus("Le barème doit contenir une liste de questions.")
    ids_questions, ids_criteres = set(), set()
    total = 0
    for question in questions:
        maximum = _maximum(question, ids_questions, "la question", minimum=1)
        criteres = question.get("criteres")
        if not isinstance(criteres, list) or not criteres:
            raise Refus(f"La question {question['id']} doit décrire ses critères.")
        total_criteres = 0
        for critere in criteres:
            maximum_critere = _maximum(critere, ids_criteres, "le critère", minimum=0)
            total_criteres += maximum_critere
            if "valeurs_unites" in critere:
                valeurs = critere["valeurs_unites"]
                if (not isinstance(valeurs, list) or not valeurs
                        or any(type(valeur) is not int or not 0 <= valeur <= maximum_critere for valeur in valeurs)
                        or len(set(valeurs)) != len(valeurs)):
                    raise Refus(f"Liste de crédits invalide pour le critère {critere['id']}.")
        if total_criteres != maximum:
            raise Refus(f"Le maximum de la question {question['id']} diffère de la somme de ses critères.")
        total += maximum
    if "max_unites" in bareme and (type(bareme["max_unites"]) is not int or bareme["max_unites"] != total):
        raise Refus("Le total déclaré du barème diffère de la somme des questions.")


def _ecrire(fichier, octets, crees):
    with fichier.open("xb") as flux:
        crees.append(fichier)
        flux.write(octets)
        flux.flush()
        os.fsync(flux.fileno())


def initialiser_evaluation(dossier, bareme):
    dossier = Path(dossier)
    try:
        brut = Path(bareme).read_bytes()
        structure = json.loads(brut.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as erreur:
        raise Refus("Le fichier de barème est illisible.") from erreur
    valider_bareme(structure)
    identite = {"version": 1, "evaluation_id": uuid4().hex}

    crees = []
    try:
        if dossier.is_symlink():
            raise Refus("Choisissez un dossier neuf ou vide, sans lien symbolique.")
        try:
            dossier.mkdir(parents=True, mode=0o700)
        except FileExistsError:
            if not dossier.is_dir() or any(dossier.iterdir()):
                raise Refus("Choisissez un dossier neuf ou vide pour cette évaluation.") from None
        else:
            crees.append(dossier)

        references = dossier / REFERENCES
        for chemin in (references, dossier / "01_pages", dossier / "prive"):
            chemin.mkdir(mode=0o700)
            crees.append(chemin)
        _ecrire(references / BAREME, brut, crees)
        _ecrire(references / IDENTITE, (json.dumps(identite) + "\n").encode("utf-8"), crees)
    except OSError as erreur:
        for chemin in reversed(crees):
            try:
                chemin.rmdir() if chemin.is_dir() else chemin.unlink(missing_ok=True)
            except OSError:
                pass
        raise Refus("Impossible d’initialiser l’évaluation. Vérifiez que le dossier est vide et accessible.") from erreur
    return identite


if __name__ == "__main__":
    analyse = argparse.ArgumentParser(description=__doc__)
    analyse.add_argument("dossier", help="Nouveau dossier de l’évaluation (ou dossier vide)")
    analyse.add_argument("bareme", help="Fichier JSON du barème de cette évaluation")
    options = analyse.parse_args()
    try:
        identite = initialiser_evaluation(options.dossier, options.bareme)
    except Refus as erreur:
        analyse.error(str(erreur))
    print(f"Évaluation créée · {identite['evaluation_id']}")
