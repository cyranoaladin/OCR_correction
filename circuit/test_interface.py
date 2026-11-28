"""Contrôles HTML des écrans fictifs."""

import json
import re

from app import creer_app
from test_app import demo, env, evaluer  # noqa: F401 - fixtures partagées


def test_le_bouton_de_confrontation_est_inactif_au_clavier_en_demo(demo):
    _, client = demo
    page = client.get("/copie/C01", base_url="https://labomaths.tn")
    assert page.status_code == 200
    bouton = re.search(r"<button\b([^>]*)>Confronter à la vérification IA</button>", page.get_data(as_text=True))
    assert bouton is not None
    assert "disabled" in bouton.group(1).split()


def test_bilan_presentant_des_rubriques_structurees_sans_leur_format_interne(env):
    base, client = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "Justification vérifiée.")
    dossier = base / "04_bilans" / "C01"
    dossier.mkdir(parents=True)
    (dossier / "bilan.json").write_text(json.dumps({
        "reussites": [{"texte": "Raisonnement juste.", "criteres": ["1.1.1", "1.1.2"], "page": 1}],
        "priorites": [{"conseil": "Détaille le calcul.", "question": "1.2"}],
        "plan_de_travail": ["Reprendre la démonstration."],
    }), encoding="utf-8")

    page = client.get("/copie/C01/bilan")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Critères 1.1.1, 1.1.2" in html
    assert "Question 1.2" in html
    assert all(texte in html for texte in ("Raisonnement juste.", "Détaille le calcul.", "Reprendre la démonstration."))
    assert "{&#39;texte&#39;" not in html


def test_ouvrir_la_copie_a_verifier_sans_quitter_le_formulaire_harmonisation(env):
    _, client = env
    evaluer(env, confronter=True)
    page = client.get("/harmonisation?source=C01&question=1.2&origine=reexamen")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert re.search(r'<a\b[^>]*href="/copie/C01"[^>]*target="_blank"[^>]*>Voir le scan</a>', html)


def test_preuve_page_physique_disponible_et_preuves_sans_repere(env):
    base, client = env
    circuit = evaluer(env)
    pages = base / "01_pages" / "C01"
    (pages / "p08_vue.jpg").write_bytes((pages / "p01_vue.jpg").read_bytes())
    dossier = base / "03_corrections" / "C01"
    dossier.mkdir(parents=True)
    (dossier / "decisions_finales.json").write_text(json.dumps({"copie": "C01", "criteres": [
        {"id": "1.1.1", "unites": 4, "preuve": "Preuve à la page huit.", "page_pdf": 8},
        {"id": "1.1.2", "unites": 2, "preuve": "Preuve sans scan disponible.", "page_pdf": 2},
        {"id": "1.2.1", "unites": 4, "preuve": "Repère incorrect.", "page_pdf": "8"},
    ]}), encoding="utf-8")
    circuit.confronter("C01")

    html = client.get("/copie/C01/arbitrage").get_data(as_text=True)
    assert 'href="#scan-C01-8"' in html and 'data-page-physique="8"' in html
    assert 'href="#scan-C01-2"' not in html
    assert html.count("Voir la preuve") == 1
    assert html.count("À localiser sur la copie") == 2
    assert "Preuve sans scan disponible." in html


def test_annotation_disponible_garde_page_sans_inventer_de_position(env):
    base, client = env
    circuit = evaluer(env, confronter=True)
    circuit.arbitrer("C01", "1.1", True, "Preuve lue.")
    dossier = base / "04_bilans" / "C01"
    dossier.mkdir(parents=True)
    (dossier / "bilan.json").write_text(json.dumps({"annotations": [
        {"page": 1, "y_pct": 35.5, "texte": "Annotation localisée."},
        {"page": 1, "y_pct": 145, "texte": "Annotation sur la page entière."},
        {"page": 8, "texte": "Annotation sans scan disponible."},
    ]}), encoding="utf-8")

    html = client.get("/copie/C01/bilan").get_data(as_text=True)
    assert 'data-y-pct="35.5"' in html
    assert 'data-y-pct="145"' not in html
    assert html.count('href="#scan-C01-1"') == 2
    assert 'href="#scan-C01-8"' not in html
    assert "Annotation sans scan disponible." in html


def test_le_bareme_de_la_question_reste_accessible_depuis_la_notation(env):
    base, client = env
    fichier = base / "00_references" / "bareme_valide.json"
    bareme = json.loads(fichier.read_text())
    bareme["questions"][1]["criteres"][0]["attendu"] = "Justification attendue pour cette question."
    fichier.write_text(json.dumps(bareme), encoding="utf-8")
    app = creer_app(base, horloge=client.application.config["HORLOGE_TEST"])
    html = app.test_client().get("/copie/C01").get_data(as_text=True)
    assert 'href="#bareme-1.2"' in html
    assert 'id="bareme-1.2"' in html
    assert "Justification attendue pour cette question." in html
