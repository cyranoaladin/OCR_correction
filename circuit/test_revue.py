"""Matrice, comparaison et accès à la revue de classe sur données fictives."""
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from flask import template_rendered

from app import creer_app
from modele import Circuit
from test_modele import BAREME, Horloge, ia, saisie_verrouillee


@pytest.fixture
def evaluation_revue(tmp_path):
    references = tmp_path / "00_references"
    references.mkdir()
    (references / "bareme_valide.json").write_text(json.dumps(BAREME))
    for n in range(1, 31):
        dossier = tmp_path / "01_pages" / f"C{n:02d}"
        dossier.mkdir(parents=True)
        for p in (1, 2):
            (dossier / f"p{p:02d}_vue.jpg").write_bytes(f"Scan fictif, copie {n}, page {p}".encode())

    horloge = Horloge()
    circuit = Circuit(tmp_path, horloge=horloge)
    for copie, unites_ia in (("C01", 2), ("C02", 0), ("C03", 1)):
        saisie_verrouillee(circuit, copie, {"1.1": 0, "1.2": 3})
        ia(circuit, copie, {"1.1.1": unites_ia, "1.1.2": 0, "1.2.1": 3})
        circuit.confronter(copie)
    circuit.arbitrer("C01", "1.1", True, "Méthode vérifiée sur le scan fictif.")
    circuit.enregistrer_saisie("C04", {"1.2": 0}, {})
    app = creer_app(tmp_path, horloge=horloge)
    app.config.update(TESTING=True)
    return circuit, app


def test_revue_matrice_de_trente_copies(evaluation_revue):
    circuit, app = evaluation_revue
    contextes = []

    def recevoir(sender, template, context, **extra):
        contextes.append(context)

    avant = circuit.journal.read_bytes()
    with template_rendered.connected_to(recevoir, app):
        response = app.test_client().get("/revue?question=1.1")
    assert response.status_code == 200
    assert b"data-revue-matrice" in response.data
    vue = contextes[-1]
    assert vue["question"] == "1.1"
    assert list(vue["questions"]) == ["1.1", "1.2"]
    assert len(vue["lignes"]) == 30
    lignes = {ligne["copie"]: ligne["cellules"] for ligne in vue["lignes"]}
    assert lignes["C01"]["1.1"]["etat"] == "acquis"
    assert lignes["C01"]["1.1"]["points"] == 2
    assert lignes["C02"]["1.1"]["etat"] == "acquis"
    assert lignes["C02"]["1.1"]["points"] == 0
    assert lignes["C03"]["1.1"]["etat"] == "attente"
    assert lignes["C03"]["1.1"]["hausse"] == 1
    assert lignes["C04"]["1.1"]["etat"] == "absent"
    assert lignes["C04"]["1.1"]["points"] is None
    assert lignes["C04"]["1.2"]["etat"] == "saisie"
    assert lignes["C04"]["1.2"]["points"] == 0
    assert circuit.journal.read_bytes() == avant


def test_formulaire_revue_conserve_la_file_active(evaluation_revue):
    _, app = evaluation_revue
    response = app.test_client().get("/revue?question=1.1&etat=a_noter")
    assert response.status_code == 200
    assert b'<input type="hidden" name="etat" value="a_noter">' in response.data


def test_revue_compare_deux_scans_et_prepare_harmonisation_sans_ecriture(evaluation_revue):
    circuit, app = evaluation_revue
    client = app.test_client()
    avant = {p.relative_to(circuit.dossier): p.read_bytes()
             for p in circuit.dossier.rglob("*") if p.is_file()}
    response = client.get("/revue?question=1.1&gauche=C01&droite=C02")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "data-revue-comparaison" in html
    for copie in ("C01", "C02"):
        assert f'data-revue-copie="{copie}"' in html
        for page in ("p01_vue.jpg", "p02_vue.jpg"):
            url = f"/page/{copie}/{page}"
            assert f'src="{url}?w=1600"' in html
            assert f'href="{url}"' in html
            assert client.get(url).status_code == 200
    assert len(re.findall(r'data-visionneuse[\s>]', html)) == 2
    identifiants = re.findall(r'\bid="([^"]+)"', html)
    assert len(identifiants) == len(set(identifiants))
    assert {"scan-C01-1", "scan-C01-2", "scan-C02-1", "scan-C02-2"} <= set(identifiants)
    liens = re.findall(r'href="(/harmonisation\?[^"]+)"', html)
    parametres = parse_qs(urlsplit(unquote(liens[0]).replace("&amp;", "&")).query)
    assert parametres["source"] == ["C01"]
    assert parametres["question"] == ["1.1"]
    assert parametres["origine"] == ["arbitrage"]
    assert parametres["cibles"] == ["C01", "C02"]
    assert client.get(liens[0].replace("&amp;", "&")).status_code == 200
    assert {p.relative_to(circuit.dossier): p.read_bytes()
            for p in circuit.dossier.rglob("*") if p.is_file()} == avant


def test_revue_isole_une_copie_alteree(evaluation_revue):
    circuit, app = evaluation_revue
    arbitrages = circuit.dossier / "arbitrages" / "C01.json"
    arbitrages.write_text("null")
    response = app.test_client().get("/revue?question=1.1&gauche=C01&droite=C02")
    assert response.status_code == 200
    assert b'data-revue-copie="C02"' in response.data
    assert "Altérée" in response.get_data(as_text=True)


def test_revue_presente_un_journal_illisible_sans_harmonisation(evaluation_revue):
    circuit, app = evaluation_revue
    circuit.journal.write_text("null\n")
    response = app.test_client().get("/revue?question=1.1&gauche=C01&droite=C02")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Journal du circuit altéré" in html
    assert "Harmoniser depuis" not in html
    assert html.count('data-revue-etat="alteree"') == 62


@pytest.mark.parametrize("requete, statut", [
    ("question=inconnue", 400),
    ("question=1.1&gauche=C01&droite=C99", 404),
    ("question=1.1&gauche=C01&droite=C01", 400),
])
def test_revue_refuse_une_selection_invalide(evaluation_revue, requete, statut):
    _, app = evaluation_revue
    assert app.test_client().get(f"/revue?{requete}").status_code == statut


def test_revue_non_disponible_en_demo(evaluation_revue):
    circuit, _ = evaluation_revue
    client = creer_app(circuit.base, demo=True).test_client()
    assert client.get("/revue", base_url="https://labomaths.tn").status_code == 404
