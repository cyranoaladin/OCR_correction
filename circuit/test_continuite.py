"""Recette HTTP de la file et des repères du poste local."""

from modele import Circuit
from test_app import env, ia, jeton, vues  # noqa: F401 - fixtures partagées


def ajouter_copies(base, *codes):
    for code in codes:
        (base / "01_pages" / code).mkdir()


def test_file_filtree_garde_ses_voisins_apres_un_changement_d_etat(env, vues):
    base, client = env
    ajouter_copies(base, "C02", "C03", "C04")
    Circuit(base).enregistrer_saisie("C02", {"1.1": 4}, {})
    assert client.get("/?etat=a_noter").status_code == 200
    assert [ligne["copie"] for ligne in vues[-1]["lignes"]] == ["C01", "C03", "C04"]
    assert vues[-1]["total"] == 4
    assert [ligne["action_url"] for ligne in vues[-1]["lignes"]] == [
        "/copie/C01?etat=a_noter", "/copie/C03?etat=a_noter", "/copie/C04?etat=a_noter",
    ]

    route_copie = "/copie/C01?etat=a_noter"
    csrf = jeton(client, route_copie)
    navigation = vues[-1]["navigation"]
    assert navigation["precedente"] is None and navigation["suivante"]["copie"] == "C03"
    resultat = client.post("/copie/C01/saisie?etat=a_noter", data={"csrf": csrf, "points_1.1": "1"})
    assert resultat.status_code == 303 and resultat.location == route_copie
    assert client.get(resultat.location).status_code == 200
    navigation = vues[-1]["navigation"]
    assert navigation["position"] is None and navigation["total"] == 2
    assert navigation["suivante"]["action_url"] == "/copie/C03?etat=a_noter"

    assert client.get("/copie/C03?etat=a_noter").status_code == 200
    navigation = vues[-1]["navigation"]
    assert navigation["precedente"] is None
    assert navigation["suivante"]["action_url"] == "/copie/C04?etat=a_noter"
    assert navigation["position"] == 1 and navigation["total"] == 2


def test_file_generale_ouvre_l_action_courante_du_voisin(env, vues):
    base, client = env
    ajouter_copies(base, "C02", "C03")
    circuit = Circuit(base, horloge=client.application.config["HORLOGE_TEST"])
    circuit.enregistrer_saisie("C02", {"1.1": 4, "1.2": 6}, {})
    circuit.verrouiller("C02")
    ia(base, {"1.1.1": 4, "1.1.2": 3, "1.2.1": 4}, copie="C02")
    circuit.confronter("C02")

    assert client.get("/copie/C01?etat=toutes").status_code == 200
    assert vues[-1]["navigation"]["suivante"]["action_url"] == "/copie/C02/arbitrage?etat=toutes"
    assert client.get("/reprendre/C02?etat=toutes").location == "/copie/C02/arbitrage?etat=toutes"
    assert client.get("/copie/C02/arbitrage?etat=toutes").status_code == 200
    navigation = vues[-1]["navigation"]
    assert navigation["precedente"]["action_url"] == "/copie/C01?etat=toutes"
    assert navigation["suivante"]["action_url"] == "/copie/C03?etat=toutes"


def test_reprise_ne_montre_pas_la_racine_et_refuse_les_valeurs_inconnues(env, vues):
    base, client = env
    assert client.get("/copie/C01?etat=https://exemple.invalid").status_code == 200
    vue = vues[-1]
    assert vue["file_active"] == ""
    assert str(base) not in vue["reprise_evaluation"]
    assert client.get("/reprendre/C99").status_code == 404
    assert client.get("/reprendre/C01?etat=https://exemple.invalid").location == "/copie/C01"


def test_choix_de_question_en_harmonisation_conserve_la_file(env):
    _, client = env
    resultat = client.get("/harmonisation?source=C01&origine=reexamen&etat=brouillon")
    assert resultat.status_code == 200
    assert 'name="etat" value="brouillon"' in resultat.get_data(as_text=True)
