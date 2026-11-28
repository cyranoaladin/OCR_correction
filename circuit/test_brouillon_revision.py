"""Écritures de brouillon issues de deux onglets et traitement des champs invalides."""

from modele import Circuit
from test_app import champ_cache, env, saisir  # noqa: F401 - fixture partagée


def jetons(page):
    return {nom: champ_cache(page, nom) for nom in ("csrf", "revision")}


def test_deux_onglets_refusent_le_second_brouillon_perime(env):
    base, client = env
    url = "/copie/C01"
    premier, autre = jetons(client.get(url)), jetons(client.get(url))
    reponse = client.post(url + "/saisie", data={**premier, "points_1.1": "1,25", "points_1.2": "1"})
    assert reponse.status_code == 303
    reponse = client.post(url + "/saisie", data={**autre, "points_1.1": "2", "commentaire_1.1": "Texte du deuxième onglet"})
    assert reponse.status_code == 409
    assert "autre onglet" in reponse.get_data(as_text=True)
    assert "Texte du deuxième onglet" in reponse.get_data(as_text=True)
    assert Circuit(base).saisie("C01")["points"] == {"1.1": 5, "1.2": 4}
    relu = jetons(client.get(url))
    assert client.post(url + "/saisie", data={**relu, "points_1.1": "2"}).status_code == 303
    assert Circuit(base).saisie("C01")["points"] == {"1.1": 8}


def test_brouillon_partiel_garde_les_points_valides_et_demande_correction_avant_verrou(env):
    base, client = env
    saisir(client, points=("1", "1,5"), verrouiller=False)
    url = "/copie/C01"
    version = jetons(client.get(url))
    r = client.post(url + "/saisie", data={**version, "points_1.1": "1,25", "points_1.2": "0,3",
                                            "action": "preparer_verrouillage"})
    assert r.status_code == 400
    brouillon = Circuit(base).saisie("C01")
    assert brouillon["points"] == {"1.1": 5, "1.2": 6}
    assert brouillon["a_corriger"] == {"1.2": "0,3"}
    assert client.get(url + "/confirmation-verrouillage").status_code == 409
    recharge = client.get(url)
    assert 'value="0,3"' in recharge.get_data(as_text=True)
    assert 'aria-invalid="true"' in recharge.get_data(as_text=True)
    r = client.post(url + "/saisie", data={**jetons(recharge), "points_1.1": "1,25", "points_1.2": "0,5",
                                            "action": "preparer_verrouillage"})
    assert r.status_code == 303
    assert Circuit(base).saisie("C01")["points"] == {"1.1": 5, "1.2": 2}
    assert client.get(r.location).status_code == 200
