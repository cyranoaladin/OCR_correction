"""Témoins d’audit sur les entrées et l’affichage du poste."""

from copy import deepcopy
from datetime import datetime

import pytest

from initialiser import valider_bareme
from modele import Refus
from test_app import env  # noqa: F401 - fixture partagée
from test_brouillon_auto import instantane
from test_modele import BAREME


@pytest.mark.parametrize("pas", [0.25, 0.5, 1])
def test_quarts_de_point_exacts_acceptes(pas):
    bareme = deepcopy(BAREME)
    bareme["unite_en_points"] = pas
    valider_bareme(bareme)


def test_pas_non_multiple_du_quart_refuse():
    bareme = deepcopy(BAREME)
    bareme["unite_en_points"] = 0.1
    with pytest.raises(Refus, match="quart"):
        valider_bareme(bareme)


def test_correspondance_locale_invalide_garde_le_tableau_et_signale_le_probleme(env):
    base, client = env
    page = client.get("/")
    assert page.status_code == 200 and "ALPHA Alice" in page.get_data(as_text=True)
    (base / "prive" / "correspondance.json").write_text('{"copies":', encoding="utf-8")
    page = client.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "La liste locale des élèves est illisible" in html
    assert "Noter la copie" in html


def test_affichage_prend_le_fuseau_configure(env, monkeypatch):
    from app import creer_app

    base, _ = env
    instant = "2026-11-27T23:30:00+00:00"
    monkeypatch.setenv("ATELIER_TZ", "Europe/Paris")
    assert creer_app(base).jinja_env.filters["jour"](instant) == "28/11/2026"
    monkeypatch.setenv("ATELIER_TZ", "America/Toronto")
    assert creer_app(base).jinja_env.filters["jour"](instant) == "27/11/2026"
    monkeypatch.setenv("ATELIER_TZ", "Fuseau/Inconnu")
    with pytest.raises(Refus, match="ATELIER_TZ"):
        creer_app(base)


@pytest.mark.parametrize(("fuseau", "jour", "heure"), [
    (None, "15/07/2026", "23 h 30"),
    ("Europe/Paris", "16/07/2026", "00 h 30"),
])
def test_fuseau_ete_sur_date_et_sauvegarde_du_brouillon(env, monkeypatch, fuseau, jour, heure):
    from app import creer_app

    if fuseau is None:
        monkeypatch.delenv("ATELIER_TZ", raising=False)
    else:
        monkeypatch.setenv("ATELIER_TZ", fuseau)
    base, _ = env
    instant = "2026-07-15T22:30:00+00:00"
    app = creer_app(base, horloge=lambda: datetime.fromisoformat(instant))
    assert app.jinja_env.filters["jour"](instant) == jour
    client = app.test_client()
    csrf, brouillon = instantane(client)
    resultat = client.post("/copie/C01/brouillon", json=brouillon, headers=csrf)
    assert resultat.status_code == 200
    assert resultat.get_json()["heure_enregistrement"] == heure
    assert resultat.get_json()["enregistree_le"].endswith("+00:00")
def test_libelle_du_bareme_utilise_le_singulier_en_dessous_de_deux(env):
    _, client = env
    jinja = client.application.jinja_env
    with client.application.app_context():
        macro = jinja.get_template("bareme_question.html").module.attendu_bareme
        for unites, libelle in ((0, "0 point"), (3, "0,75 point"), (6, "1,5 point"), (8, "2 points")):
            contenu = str(macro({"id": "Q", "max_unites": unites, "criteres": [
                {"id": "C", "max_unites": unites, "attendu": "Fictif"},
            ]}))
            assert contenu.count(f">{libelle}</span>") == 2

