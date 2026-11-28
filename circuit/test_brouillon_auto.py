"""La sauvegarde sans rechargement partage les gardes de la saisie manuelle."""

from app import creer_app
from modele import Circuit
from test_app import champ_cache, env


def instantane(client):
    page = client.get("/copie/C01")
    return ({"X-Circuit-CSRF": champ_cache(page, "csrf")}, {
        "revision": champ_cache(page, "revision"),
        "points": {"1.1": "1,25", "1.2": "0,3"},
        "commentaires": {"1.1": "Raisonnement clair.\nDévelopper la conclusion.", "1.2": ""},
    })


def test_autosave_enregistre_les_points_valides_et_rend_la_nouvelle_revision(env):
    base, client = env
    csrf, brouillon = instantane(client)
    url = "/copie/C01/brouillon"
    sans_csrf = client.post(url, json=brouillon)
    assert sans_csrf.status_code == 400 and Circuit(base).saisie("C01") is None
    sauvegarde = client.post(url, json=brouillon, headers=csrf)
    assert sauvegarde.status_code == 200 and sauvegarde.is_json
    donnees = sauvegarde.get_json()
    circuit = Circuit(base)
    assert donnees["revision"] == circuit.revision_saisie("C01") != brouillon["revision"]
    assert donnees["enregistree_le"] == circuit.saisie("C01")["enregistree_le"]
    assert " h " in donnees["heure_enregistrement"]
    assert list(donnees["erreurs"]) == ["1.2"]
    assert circuit.saisie("C01")["points"] == {"1.1": 5}
    assert circuit.saisie("C01")["a_corriger"] == {"1.2": "0,3"}
    assert circuit.saisie("C01")["commentaires"] == {"1.1": brouillon["commentaires"]["1.1"]}
    assert "Brouillon enregistré à" in client.get("/copie/C01").get_data(as_text=True)

    brouillon["revision"] = donnees["revision"]
    brouillon["points"]["1.2"] = "1/2"
    nouvelle = client.post(url, json=brouillon, headers=csrf).get_json()
    assert nouvelle["erreurs"] == {} and nouvelle["revision"] == circuit.revision_saisie("C01")
    assert circuit.saisie("C01")["points"] == {"1.1": 5, "1.2": 2}
    assert not circuit.est_verrouillee("C01")


def test_autosave_refuse_revision_perimee_instantane_incomplet_et_demo(env):
    base, client = env
    csrf, brouillon = instantane(client)
    url = "/copie/C01/brouillon"
    invalide = client.post(url, json={**brouillon, "points": {"1.1": "0"}}, headers=csrf)
    assert invalide.status_code == 400 and Circuit(base).saisie("C01") is None
    assert client.post(url, json=brouillon, headers=csrf).status_code == 200
    ecriture = Circuit(base).saisie("C01")
    retard = client.post(url, json={**brouillon, "points": {"1.1": "0", "1.2": "0"}}, headers=csrf)
    assert retard.status_code == 409 and retard.get_json()["code"] == "brouillon_perime"
    assert "revision" not in retard.get_json() and Circuit(base).saisie("C01") == ecriture
    demo = creer_app(base, demo=True).test_client()
    assert demo.post(url, json=brouillon, headers=csrf).status_code == 403
