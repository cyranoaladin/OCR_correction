from fastapi.testclient import TestClient


def new_client(tmp_path):
    try:
        from atelier.api import create_app
    except ModuleNotFoundError as exc:
        raise AssertionError("Le serveur persistant doit être disponible") from exc
    return TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8765",
                      headers={"X-Atelier": "1"})


def test_csv_homonyms_and_persistence(tmp_path):
    payload = {"year": "2026-2027", "csv": "\ufeffstudent_id;nom;prenom;classe;groupe\n001;L’Écuyer;Éli;1A;G1\n002;L’Écuyer;Éli;1A;G2\n003;;Éli;1A;G2"}
    with new_client(tmp_path) as client:
        preview = client.post("/api/v1/students/preview", json=payload)
        assert preview.status_code == 200, preview.text
        assert len(preview.json()["errors"]) == 1
        assert not client.get("/api/v1/state").json()["students"]
        assert client.post("/api/v1/students/import", json=payload).status_code == 422
        payload["csv"] = payload["csv"].rsplit("\n", 1)[0]
        response = client.post("/api/v1/students/import", json=payload)
        assert response.status_code == 200, response.text
        assert client.post("/api/v1/students/import", json=payload).status_code == 200
    with new_client(tmp_path) as client:
        data = client.get("/api/v1/state").json()
        assert [(s["student_id"], s["nom"], s["prenom"]) for s in data["students"]] == [
            ("001", "L’Écuyer", "Éli"), ("002", "L’Écuyer", "Éli")]
        assert {g["name"] for g in data["groups"]} == {"1A", "G1", "G2"}


def test_origin_and_host_are_enforced(tmp_path):
    with new_client(tmp_path) as client:
        assert client.post("/api/v1/groups", headers={"Origin": "https://ailleurs.invalid"},
                           json={"name": "1A", "year": "2026-2027"}).status_code == 403
        assert client.get("/api/v1/state", headers={"Host": "ailleurs.invalid"}).status_code == 403
        assert client.post("/api/v1/groups", headers={"X-Atelier": "0"},
                           json={"name": "1A", "year": "2026-2027"}).status_code == 403
        assert client.post("/api/v1/groups", json={"name": "1A", "year": "2026-2027"}).status_code == 200
