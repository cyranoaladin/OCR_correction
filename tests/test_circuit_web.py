import re
from contextlib import ExitStack
from http.cookiejar import CookieJar

from starlette.testclient import TestClient

from atelier.circuit_runtime import DOSSIER_CIRCUIT, charger_module
from atelier.store import Store
from test_circuit_preparation import _confirm, _evaluation, _instructions, _preview
from test_core import new_client


def test_montage_circuit_isole_l_evaluation_et_conserve_la_session(tmp_path, monkeypatch):
    from atelier import circuit_web

    allocations = {}
    monkeypatch.setattr(circuit_web, "circuit_base", lambda _store, identifier: allocations[identifier])
    with new_client(tmp_path) as client:
        for identifier in (1, 2):
            dossier = tmp_path / "circuits" / str(identifier)
            dossier.parent.mkdir(exist_ok=True)
            charger_module("initialiser").initialiser_evaluation(dossier, DOSSIER_CIRCUIT / "fixtures/bareme_demo.json")
            (dossier / "01_pages" / "C01").mkdir()
            allocations[identifier] = dossier
        premier = client.get("/circuit/1/copie/C01")
        assert premier.status_code == 200
        assert 'href="/circuit/1/static/circuit.css"' in premier.text
        assert 'href="/#/evaluations/1/circuit"' in premier.text
        assert "Path=/circuit/1" in premier.headers.get_list("set-cookie")[0]
        csrf = re.search(r'name="csrf" value="([^"]+)"', premier.text)[1]
        assert client.post("/circuit/2/copie/C01/saisie", data={"csrf": csrf, "points_1.1": "1"}).status_code == 400
        assert client.get("/circuit/1/static/circuit.css").status_code == 200

        from atelier.api import create_app
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8765", cookies=client.cookies) as relance:
            assert relance.get("/circuit/1/copie/C01").status_code == 200
            sortie = relance.post("/circuit/1/copie/C01/saisie", data={"csrf": csrf, "points_1.1": "1"},
                                   follow_redirects=False)
            assert sortie.status_code == 303, sortie.text
            assert sortie.headers["location"].startswith("/circuit/1/")
        circuit = charger_module("modele").Circuit
        assert circuit(allocations[1]).saisie("C01") is not None
        assert circuit(allocations[2]).saisie("C01") is None


def test_montage_absent_et_requete_etrangere_sont_refuses(tmp_path):
    with new_client(tmp_path) as client:
        assert client.get("/circuit/999/").status_code == 404
        assert client.get("/circuit/999/", headers={"Host": "tiers.invalid"}).status_code == 403
        assert client.post("/circuit/999/", headers={"Origin": "https://tiers.invalid"}).status_code == 403


def test_deux_ports_locaux_conservent_les_formulaires_du_meme_navigateur(tmp_path, monkeypatch):
    from atelier.api import create_app

    cookies = CookieJar()
    formulaires = []
    with ExitStack() as services:
        for port in (8794, 8795):
            monkeypatch.setenv("ATELIER_PORT", str(port))
            racine = tmp_path / str(port)
            app = create_app(racine)
            identifier, _, _ = _evaluation(app.state.store)
            origine = f"http://127.0.0.1:{port}"
            client = services.enter_context(TestClient(app, base_url=origine, cookies=cookies,
                                                       headers={"X-Atelier": "1"}))
            assert _instructions(client, identifier).status_code == 200
            assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
            chemin = f"/circuit/{identifier}/copie/C001"
            reponse = client.get(chemin)
            assert reponse.status_code == 200
            csrf = re.search(r'name="csrf" value="([^"]+)"', reponse.text)[1]
            formulaires.append((client, origine, chemin, csrf))

        for client, origine, chemin, csrf in formulaires:
            reponse = client.post(chemin + "/saisie", data={"csrf": csrf, "points_Q1": "1"},
                                   headers={"Origin": origine, "Referer": origine + chemin}, follow_redirects=False)
            assert reponse.status_code == 303, reponse.text


def test_impact_dissociation_signale_la_copie_deja_liee_au_circuit(tmp_path):
    store = Store(tmp_path)
    store.init()
    identifier, _, _ = _evaluation(store)
    with new_client(tmp_path) as client:
        [eleve] = client.get("/api/v1/state").json()["students"]
        impact = f"/api/v1/students/{eleve['id']}/privacy/impact"
        assert not any(item["code"] == "circuit_actif" for item in client.get(impact).json()["blockers"])
        assert _instructions(client, identifier).status_code == 200
        assert _confirm(client, identifier, _preview(client, identifier)["revision"]).status_code == 200
        protection = client.get(impact).json()
        assert any(item["code"] == "circuit_actif" for item in protection["blockers"])
        assert protection["deletion_available"] is False and protection["dissociation_available"] is False
