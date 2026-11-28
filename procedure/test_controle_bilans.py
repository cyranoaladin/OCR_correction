"""Témoins dans les deux sens pour le contrôle des bilans rédigés par profil."""
import copy

import pytest

from controle_bilans import ErreurBilan, controler

CRITERES = ["1.1.1", "1.1.2", "1.2.1"]
ENVOI = {"version": 1, "codes": {}, "profils": [{"profil": "P01", "resultats": {"1.1.1": "A", "1.1.2": "P", "1.2.1": "N"}},
                                               {"profil": "P02", "resultats": {"1.1.1": "A", "1.1.2": "A", "1.2.1": "A"}}]}


def bilans():
    return {"version": 1, "bilans": [
        {"profil": "P01", "synthese": "Le discriminant est calculé avec exactitude. La priorité est de conclure l'inéquation par un ensemble solution.",
         "reussites": [{"critere": "1.1.1", "texte": "Le calcul du discriminant est exact."}],
         "priorites": [{"critere": "1.2.1", "constat": "L'ensemble solution n'est pas donné.", "action": "Lire le tableau de signes et écrire S = …"},
                       {"critere": "1.1.2", "constat": "Une seule racine est trouvée.", "action": "Calculer les deux racines avec ±√Δ."}]},
        {"profil": "P02", "synthese": "Toutes les étapes attendues sont réussies. Pour aller plus loin, justifier le maximum par une inégalité.",
         "reussites": [{"critere": "1.2.1", "texte": "L'ensemble solution est exact, crochets compris."}], "priorites": []}]}


def test_bilans_legitimes_acceptes():
    assert controler(ENVOI, bilans()) == 2


@pytest.mark.parametrize("altere", [
    lambda b: b["bilans"].pop(),                                                     # profil sans bilan
    lambda b: b["bilans"].append(copy.deepcopy(b["bilans"][0])),                     # bilan en double
    lambda b: b["bilans"][0].update({"profil": "P09"}),                              # profil inconnu
    lambda b: b["bilans"][0]["reussites"].append({"critere": "1.2.1", "texte": "Bien."}),   # réussite sur un critère non acquis
    lambda b: b["bilans"][1]["priorites"].append({"critere": "1.1.1", "constat": "x", "action": "y"}),  # priorité sur un critère acquis
    lambda b: b["bilans"][0]["reussites"].append({"critere": "9.9.9", "texte": "Bien."}),   # critère hors profil
    lambda b: b["bilans"][0].update({"eleve": "Lina"}),                              # champ inattendu
])
def test_structure_alteree_refusee(altere):
    b = bilans()
    altere(b)
    with pytest.raises(ErreurBilan):
        controler(ENVOI, b)


@pytest.mark.parametrize("phrase", [
    "Tu es un élève paresseux.",
    "Vous êtes brillant en algèbre.",
    "Cet élève manque de sérieux.",
    "Le stress a sans doute pesé sur cette copie.",
    "Il faut reprendre confiance en soi.",
    "La note de 12/20 reflète ce travail.",
    "Avec 3,5 points sur cet exercice, c'est fragile.",
    "Compte tenu de son PAP, la rédaction est courte.",
    "Les difficultés liées à la dyslexie expliquent ces erreurs.",
    "Écrivez à lina@example.invalid pour toute question.",
])
def test_formulation_interdite_refusee(phrase):
    b = bilans()
    b["bilans"][0]["synthese"] = phrase
    with pytest.raises(ErreurBilan):
        controler(ENVOI, b)


def test_formulations_proches_mais_legitimes_acceptees():
    b = bilans()
    b["bilans"][0]["synthese"] = "Le calcul est sérieux et rigoureux ; il reste à reprendre la question 2 de l'exercice 1 en 10 minutes."
    assert controler(ENVOI, b) == 2


def test_ensemble_vide_refuse():
    with pytest.raises(ErreurBilan):
        controler(ENVOI, {"version": 1, "bilans": []})
