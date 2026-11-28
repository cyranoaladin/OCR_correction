"""Recette du service local et de la restitution avant mise en service."""

import json

import pytest

import app
from creer_demo import main as creer_evaluation_fictive
from initialiser import initialiser_evaluation
from modele import Circuit, Refus
from test_app import env, ia, saisir
from test_modele import BAREME


RESTITUTION = "/copie/C01/restitution"


def preparer_bilan(env):
    base, client = env
    saisir(client)
    ia(base, {"1.1.1": 4, "1.1.2": 2, "1.2.1": 4})
    circuit = Circuit(base, horloge=client.application.config["HORLOGE_TEST"])
    circuit.confronter("C01")
    circuit.arbitrer("C01", "1.1", True, "motif privé à garder")
    dossier = base / "04_bilans" / "C01"
    dossier.mkdir(parents=True)
    contenu = {
        "copie": "C01", "appreciation": "Un raisonnement bien structuré.",
        "questions": [{"id": "1.1", "retour": "Justifie le changement de signe."}],
        "annotations": [{"page": 1, "y_pct": 40, "texte": "Un repère à ajouter ici."}],
        "reussites": [{"texte": "Ton tableau de signes est lisible.", "cle_interne": "code privé de calcul"}],
        "priorites": [{"conseil": "Précise la justification."}],
        "plan_de_travail": ["Reprends la démonstration de la question 1.1."],
    }
    (dossier / "bilan.json").write_text(json.dumps(contenu), encoding="utf-8")
    return circuit


def test_restitution_sans_note_finale_explique_quoi_faire(env):
    _, client = env
    page = client.get(RESTITUTION)
    assert page.status_code == 409
    assert "Terminez l’arbitrage" in page.get_data(as_text=True)


def test_restitution_n_expose_que_la_vue_eleve(env):
    _, client = env
    circuit = preparer_bilan(env)
    avant = circuit.journal.read_bytes()
    page = client.get(RESTITUTION)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Bilan à valider" in html
    assert "15,00" in html
    assert "Justifie le changement de signe." in html
    assert "Un repère à ajouter ici." in html
    assert 'data-y-pct="40"' in html
    assert "Ton tableau de signes est lisible." in html
    assert "Précise la justification." in html
    assert "code privé de calcul" not in html
    assert "Reprends la démonstration" in html
    assert "Comment ta copie a été corrigée" not in html
    assert "motif privé à garder" not in html
    assert "signe non justifié" not in html
    assert "signe établi en 1.1" not in html
    assert "ALPHA Alice" not in html
    assert circuit.journal.read_bytes() == avant
    assert page.headers["Cache-Control"] == "no-store"


def test_restitution_reflète_le_visa_courant(env):
    _, client = env
    circuit = preparer_bilan(env)
    circuit.valider_bilan("C01")
    avant = client.get(RESTITUTION).get_data(as_text=True)
    assert "Bilan validé" in avant
    assert "Comment ta copie a été corrigée" in avant

    source = circuit.base / "04_bilans" / "C01" / "bilan.json"
    contenu = json.loads(source.read_text(encoding="utf-8"))
    contenu["appreciation"] = "Cette appréciation a été revue."
    source.write_text(json.dumps(contenu), encoding="utf-8")
    apres = client.get(RESTITUTION).get_data(as_text=True)
    assert "Validation à renouveler" in apres
    assert "Comment ta copie a été corrigée" not in apres


def test_restitution_ne_deserialise_pas_des_structures_privees_comme_texte(env):
    _, client = env
    circuit = preparer_bilan(env)
    source = circuit.base / "04_bilans" / "C01" / "bilan.json"
    contenu = json.loads(source.read_text(encoding="utf-8"))
    contenu["questions"][0]["retour"] = {"texte": "interne", "motif": "TEMOIN_PRIVE_RETOUR"}
    contenu["annotations"][0]["texte"] = {"motif": "TEMOIN_PRIVE_ANNOTATION"}
    contenu["annotations"][0]["page"] = {"motif": "TEMOIN_PRIVE_PAGE"}
    source.write_text(json.dumps(contenu), encoding="utf-8")
    circuit.valider_bilan("C01")
    page = client.get(RESTITUTION)
    assert page.status_code == 200
    assert "TEMOIN_PRIVE" not in page.get_data(as_text=True)


def test_restitution_reste_une_route_locale(env):
    base, _ = env
    demo = app.creer_app(base, demo=True).test_client()
    assert demo.get(RESTITUTION, base_url="https://labomaths.tn").status_code == 404


def test_demo_fictive_illustre_un_acces_a_la_preuve_et_un_repere(tmp_path):
    creer_evaluation_fictive(tmp_path, etapes=True)
    demo = app.creer_app(tmp_path, demo=True).test_client()
    arbitrage = demo.get("/copie/D03/arbitrage").get_data(as_text=True)
    bilan = demo.get("/copie/D04/bilan").get_data(as_text=True)
    assert 'href="#scan-D03-2"' in arbitrage
    assert 'href="#scan-D04-2"' in bilan and 'data-y-pct="62"' in bilan


def evaluation_autonome(tmp_path):
    base = tmp_path / "evaluation"
    bareme = tmp_path / "bareme.json"
    bareme.write_text(json.dumps(BAREME), encoding="utf-8")
    initialiser_evaluation(base, bareme)
    (base / "01_pages" / "C01").mkdir()
    return base


def test_wsgi_local_charge_l_evaluation_et_les_routes_privees(tmp_path, monkeypatch):
    base = evaluation_autonome(tmp_path)
    monkeypatch.setenv("CIRCUIT_EVALUATION", str(base))
    client = app.enseignant_wsgi().test_client()
    assert client.get("/").status_code == 200
    assert client.get("/copie/C01").status_code == 200
    assert client.get("/", base_url="https://labomaths.tn").status_code == 400


def test_wsgi_local_explique_la_configuration_absente(monkeypatch):
    monkeypatch.delenv("CIRCUIT_EVALUATION", raising=False)
    with pytest.raises(RuntimeError, match="CIRCUIT_EVALUATION"):
        app.enseignant_wsgi()


def test_wsgi_local_refuse_un_dossier_historique_mais_demo_peut_le_lire(env, monkeypatch):
    base, _ = env
    monkeypatch.setenv("CIRCUIT_EVALUATION", str(base))
    with pytest.raises(Refus, match="initialiser.py"):
        app.enseignant_wsgi()
    monkeypatch.setenv("CIRCUIT_DEMO", str(base))
    demo = app.demo_wsgi().test_client()
    assert demo.get("/").status_code == 200
    assert demo.post("/copie/C01/saisie").status_code == 403


def test_wsgi_local_refuse_un_bareme_avec_un_total_de_bonus_non_pris_en_charge(tmp_path, monkeypatch):
    base = evaluation_autonome(tmp_path)
    chemin = base / "00_references" / "bareme_valide.json"
    bareme = json.loads(chemin.read_text(encoding="utf-8"))
    bareme["max_unites"] -= 1
    chemin.write_text(json.dumps(bareme), encoding="utf-8")
    monkeypatch.setenv("CIRCUIT_EVALUATION", str(base))
    with pytest.raises(Refus, match="total déclaré"):
        app.enseignant_wsgi()
