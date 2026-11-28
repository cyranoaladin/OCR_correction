"""Vérification du parcours enseignant sur une évaluation isolée."""

import json

import pytest

from app import creer_app
from modele import Circuit
from retouches import enregistrer_retours, lecture_retours
from test_app import env, ia, saisir
from test_modele import Horloge


IDENTIFIANT = "2bc0d2499cf04e20a1c7348c7640504e"
FICHE = "/copie/C01/fiche-verification"


@pytest.fixture
def poste_initialise(env):
    base, _ = env
    manifeste = base / "00_references" / "circuit_evaluation.json"
    manifeste.write_text(json.dumps({"version": 1, "evaluation_id": IDENTIFIANT}), encoding="utf-8")
    horloge = Horloge()
    client = creer_app(base, horloge=horloge).test_client()
    return base, client, horloge


def test_fiche_enseignant_apres_verrouillage_sans_donnees_privees(poste_initialise):
    _, client, _ = poste_initialise
    assert client.get(FICHE).status_code == 409
    assert "Télécharger la fiche IA" not in client.get("/copie/C01").get_data(as_text=True)
    saisir(client)
    copie = client.get("/copie/C01").get_data(as_text=True)
    assert "Télécharger la fiche IA" in copie
    reponse = client.get(FICHE)
    assert reponse.status_code == 200
    assert reponse.headers["Content-Disposition"].startswith("attachment;")
    assert reponse.headers["Cache-Control"] == "no-store"
    fiche = reponse.get_json()
    assert set(fiche) == {"copie", "evaluation_id", "reference_verification"}
    assert fiche["copie"] == "C01"
    assert fiche["evaluation_id"] == IDENTIFIANT
    assert client.get(FICHE).get_json() == fiche


def test_la_demo_n_ouvre_pas_la_fiche_de_travail(poste_initialise):
    base, client, _ = poste_initialise
    saisir(client)
    demo = creer_app(base, demo=True).test_client()
    assert demo.get(FICHE, base_url="https://labomaths.tn").status_code == 404


def test_editer_un_bilan_neuf_le_lie_a_sa_propre_evaluation(poste_initialise):
    base, client, horloge = poste_initialise
    saisir(client)
    circuit = Circuit(base, horloge=horloge)
    ia(base, {"1.1.1": 4, "1.1.2": 0, "1.2.1": 6})
    fichier = base / "03_corrections" / "C01" / "decisions_finales.json"
    resultat = {**json.loads(fichier.read_text(encoding="utf-8")), **circuit.fiche_verification("C01")}
    fichier.write_text(json.dumps(resultat), encoding="utf-8")
    circuit.confronter("C01")
    lecture = lecture_retours(circuit, "C01")
    sauve = enregistrer_retours(
        circuit, "C01", {"appreciation": "Reprends le signe.", "retours": {}, "annotations": [], "plan_de_travail": []},
        empreinte_attendue=lecture["empreinte_bilan"], revision_attendue=lecture["revision_note"],
    )
    assert sauve["bilan"]["evaluation_id"] == IDENTIFIANT
    assert sauve["bilan"]["copie"] == "C01"
    circuit.valider_bilan("C01")
    assert circuit.tracabilite("C01")["complet"]
