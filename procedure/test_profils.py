"""Témoins dans les deux sens : une grille légitime produit un envoi sans identifiant ; toute donnée en trop est refusée."""
import json

import pytest

from profils import ErreurGrille, construire, lire_grille, verifier_envoi

BAREME = {"questions": [{"id": "1.1", "criteres": [{"id": "1.1.1"}, {"id": "1.1.2"}]}, {"id": "1.2", "criteres": [{"id": "1.2.1"}]}]}
CRITERES = ["1.1.1", "1.1.2", "1.2.1"]


def grille(tmp_path, lignes, entete="eleve;1.1.1;1.1.2;1.2.1"):
    p = tmp_path / "grille.csv"
    p.write_text("\n".join([entete, *lignes]) + "\n", encoding="utf-8")
    return p


def test_grille_legitime_donne_un_envoi_sans_identifiant(tmp_path):
    g = grille(tmp_path, ["Lina Exemple;A;P;N", "Sami Exemple;A;P;N", "Yasmine Exemple;A;A;A"])
    envoi, correspondance = construire(lire_grille(g, BAREME), CRITERES, graine=7)
    texte = json.dumps(envoi, ensure_ascii=False)
    assert "Exemple" not in texte and "eleve" not in texte
    assert len(envoi["profils"]) == 2  # deux élèves au même profil ne forment qu'un profil envoyé
    assert set(correspondance) == {"Lina Exemple", "Sami Exemple", "Yasmine Exemple"}
    assert correspondance["Lina Exemple"] == correspondance["Sami Exemple"]
    verifier_envoi(envoi, CRITERES)


def test_ordre_des_profils_ne_suit_pas_la_liste_de_classe(tmp_path):
    lignes = [f"Eleve{i};{'APN'[i % 3]};{'APN'[(i // 3) % 3]};{'APN'[(i // 9) % 3]}" for i in range(27)]
    envoi, corr = construire(lire_grille(grille(tmp_path, lignes), BAREME), CRITERES, graine=11)
    ordre_classe = [corr[f"Eleve{i}"] for i in range(27)]
    assert ordre_classe != sorted(ordre_classe)


@pytest.mark.parametrize("entete,ligne", [
    ("eleve;1.1.1;1.1.2;1.2.1;PAP", "Lina;A;P;N;oui"),
    ("eleve;1.1.1;1.1.2;1.2.1;note", "Lina;A;P;N;12"),
    ("eleve;1.1.1;1.1.2;1.2.1;commentaire", "Lina;A;P;N;a oublié les bornes"),
    ("eleve;1.1.1;1.1.2", "Lina;A;P"),
])
def test_colonne_inattendue_ou_manquante_refusee(tmp_path, entete, ligne):
    with pytest.raises(ErreurGrille):
        lire_grille(grille(tmp_path, [ligne], entete), BAREME)


@pytest.mark.parametrize("valeur", ["oubli des bornes", "12", "", "Acquis"])
def test_valeur_hors_code_refusee(tmp_path, valeur):
    with pytest.raises(ErreurGrille):
        lire_grille(grille(tmp_path, [f"Lina;A;{valeur};N"]), BAREME)


def test_doublon_d_eleve_refuse(tmp_path):
    with pytest.raises(ErreurGrille):
        lire_grille(grille(tmp_path, ["Lina;A;P;N", "Lina;A;A;N"]), BAREME)


@pytest.mark.parametrize("altere", [
    lambda e: e["profils"][0].update({"eleve": "Lina"}),
    lambda e: e["profils"][0]["resultats"].update({"9.9.9": "A"}),
    lambda e: e["profils"][0]["resultats"].update({"1.1.1": "Lina a oublié"}),
    lambda e: e["profils"][0].update({"profil": "Lina"}),
    lambda e: e.update({"classe": "1re G3"}),
])
def test_porte_refuse_tout_envoi_altere(tmp_path, altere):
    envoi, _ = construire(lire_grille(grille(tmp_path, ["Lina;A;P;N", "Sami;N;N;A"]), BAREME), CRITERES, graine=3)
    verifier_envoi(envoi, CRITERES)
    altere(envoi)
    with pytest.raises(ErreurGrille):
        verifier_envoi(envoi, CRITERES)


def test_porte_refuse_l_ensemble_vide():
    with pytest.raises(ErreurGrille):
        verifier_envoi({"version": 1, "codes": {}, "profils": []}, CRITERES)
