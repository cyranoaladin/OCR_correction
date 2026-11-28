"""Création d’évaluations autonomes sur dossiers fictifs."""

import json
import runpy
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from flask import Flask

import app
from modele import Refus
from test_modele import BAREME


@pytest.fixture
def source_bareme(tmp_path):
    source = tmp_path / "bareme.json"
    source.write_text(json.dumps(BAREME), encoding="utf-8")
    return source


@pytest.mark.parametrize("existant", [False, True])
def test_initialiser_dossier_neuf_avec_seulement_son_bareme(tmp_path, source_bareme, existant):
    from initialiser import initialiser_evaluation, lire_identite

    dossier = tmp_path / "evaluation"
    if existant:
        dossier.mkdir()
    resultat = initialiser_evaluation(dossier, source_bareme)
    assert resultat == lire_identite(dossier)
    assert set(resultat) == {"version", "evaluation_id"}
    assert resultat["version"] == 1 and UUID(resultat["evaluation_id"]).hex == resultat["evaluation_id"]
    assert sorted(p.name for p in dossier.iterdir()) == ["00_references", "01_pages", "prive"]
    assert sorted(p.name for p in (dossier / "00_references").iterdir()) == ["bareme_valide.json", "circuit_evaluation.json"]
    assert (dossier / "00_references" / "bareme_valide.json").read_bytes() == source_bareme.read_bytes()
    assert not list((dossier / "01_pages").iterdir()) and not list((dossier / "prive").iterdir())


def test_initialiser_refuse_un_dossier_historique_sans_y_ecrire(tmp_path, source_bareme):
    from initialiser import initialiser_evaluation, lire_identite

    dossier = tmp_path / "evaluation"
    historique = dossier / "03_corrections" / "fictif.json"
    historique.parent.mkdir(parents=True)
    historique.write_text('{"historique":true}', encoding="utf-8")
    with pytest.raises(Refus, match="vide"):
        initialiser_evaluation(dossier, source_bareme)
    assert historique.read_text(encoding="utf-8") == '{"historique":true}'
    assert lire_identite(dossier) is None
    assert sorted(p.name for p in dossier.iterdir()) == ["03_corrections"]


@pytest.mark.parametrize("variante", ["total", "maximum_question", "fraction", "pas_nul", "criterion_duplique", "question_duplique"])
def test_initialiser_refuse_un_bareme_incoherent_avant_creation(tmp_path, source_bareme, variante):
    from initialiser import initialiser_evaluation

    mauvais = json.loads(source_bareme.read_text(encoding="utf-8"))
    if variante == "total":
        mauvais["max_unites"] -= 1
    elif variante == "maximum_question":
        mauvais["questions"][0]["max_unites"] -= 1
    elif variante == "fraction":
        mauvais["questions"][0]["criteres"][0]["max_unites"] = 1.5
    elif variante == "pas_nul":
        mauvais["unite_en_points"] = 0
    elif variante == "criterion_duplique":
        mauvais["questions"][1]["criteres"][0]["id"] = mauvais["questions"][0]["criteres"][0]["id"]
    else:
        mauvais["questions"][1]["id"] = mauvais["questions"][0]["id"]
    source_bareme.write_text(json.dumps(mauvais), encoding="utf-8")
    dossier = tmp_path / "evaluation"
    with pytest.raises(Refus):
        initialiser_evaluation(dossier, source_bareme)
    assert not dossier.exists()


@pytest.mark.parametrize("valeurs", [[0, True], [0, 1000], [], [0, 0], "0,1"])
def test_bareme_refuse_des_credits_de_critere_hors_contrat(valeurs):
    from initialiser import valider_bareme

    bareme = json.loads(json.dumps(BAREME))
    bareme["questions"][0]["criteres"][0]["valeurs_unites"] = valeurs
    with pytest.raises(Refus, match="crédit"):
        valider_bareme(bareme)


def test_deux_initialisations_concurrentes_ne_remplacent_pas_l_identite(tmp_path, source_bareme):
    from initialiser import initialiser_evaluation, lire_identite

    dossier = tmp_path / "evaluation"
    dossier.mkdir()
    with ThreadPoolExecutor(max_workers=2) as executeur:
        tentatives = [executeur.submit(initialiser_evaluation, dossier, source_bareme) for _ in range(2)]
    abouties = [t.result() for t in tentatives if t.exception() is None]
    assert len(abouties) == 1 and abouties[0] == lire_identite(dossier)
    assert sum(isinstance(t.exception(), Refus) for t in tentatives) == 1


def test_initialisation_interrompue_peut_etre_rejouee(tmp_path, source_bareme, monkeypatch):
    from initialiser import initialiser_evaluation, lire_identite

    dossier = tmp_path / "evaluation"
    mkdir = Path.mkdir

    def interrompre_scans(chemin, *args, **kwargs):
        if chemin == dossier / "01_pages":
            raise OSError("échec d'écriture simulé")
        return mkdir(chemin, *args, **kwargs)

    with monkeypatch.context() as perturbation:
        perturbation.setattr(Path, "mkdir", interrompre_scans)
        with pytest.raises(Refus):
            initialiser_evaluation(dossier, source_bareme)
    assert not dossier.exists() or not list(dossier.iterdir())
    assert initialiser_evaluation(dossier, source_bareme) == lire_identite(dossier)


@pytest.mark.parametrize("manifeste", [
    {"version": True, "evaluation_id": uuid4().hex},
    {"version": 2, "evaluation_id": uuid4().hex},
    {"version": 1, "evaluation_id": "id invalide"},
    {"version": 1, "evaluation_id": uuid4().hex, "provenance": "étrangère"},
    ["invalide"],
])
def test_lire_identite_refuse_un_manifeste_invalide(tmp_path, manifeste):
    from initialiser import lire_identite

    references = tmp_path / "00_references"
    references.mkdir()
    (references / "circuit_evaluation.json").write_text(json.dumps(manifeste), encoding="utf-8")
    with pytest.raises(Refus, match="identité"):
        lire_identite(tmp_path)


def test_point_entree_cli_ne_lance_pas_un_dossier_historique(tmp_path, source_bareme, monkeypatch, capsys):
    references = tmp_path / "00_references"
    references.mkdir()
    (references / "bareme_valide.json").write_bytes(source_bareme.read_bytes())
    monkeypatch.setattr(sys, "argv", [app.__file__, str(tmp_path)])
    appels = []
    monkeypatch.setattr(Flask, "run", lambda *a, **kw: appels.append(kw))
    with pytest.raises(SystemExit) as erreur:
        runpy.run_path(app.__file__, run_name="__main__")
    assert erreur.value.code != 0 and not appels
    assert "initialiser.py" in capsys.readouterr().err
