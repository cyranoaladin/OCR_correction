from atelier.store import Store, one
from test_receipts import browser


def test_demonstration_ouvre_un_circuit_fictif_pret_et_reutilisable(tmp_path):
    store = Store(tmp_path / "poste")
    store.init()
    with browser(store) as client:
        lancement = client.post("/api/v1/demo/circuit")
        assert lancement.status_code == 200, lancement.text
        exemple = lancement.json()
        assert client.post("/api/v1/demo/circuit").json() == exemple
        identifier = exemple["assessment_id"]
        assert exemple["url"] == f"/circuit/{identifier}/"
        preparation = client.get(f"/api/v1/assessments/{identifier}/circuit").json()
        assert preparation["active"] and preparation["readiness"]["copies"] == 2
        assert preparation["readiness"]["total_copies"] == 2
        copie = client.get(exemple["url"] + "copie/C001")
        assert copie.status_code == 200 and 'name="points_Q1"' in copie.text
    with store.transaction() as conn:
        assert one(conn, "SELECT count(*) AS n FROM job")["n"] == 0
        assert one(conn, "SELECT count(*) AS n FROM assessment")["n"] == 1
