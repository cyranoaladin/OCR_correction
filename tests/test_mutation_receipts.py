from concurrent.futures import ThreadPoolExecutor

from atelier.jobs import claim
from atelier.worker import process
from test_core import new_client
from test_workflow import multi_pdf

HEADERS = {"Idempotency-Key": "operation-fictive"}


def assessment(client):
    group = client.post("/api/v1/groups", json={"name": "Fictif", "year": "2026-2027"}).json()
    payload = {"title": "Copies fictives", "date": "2026-11-22",
               "profile": "Première EDS mathématiques", "group_id": group["id"]}
    return client.post("/api/v1/assessments", json=payload).json()["id"]


def test_copy_replay_after_restart_concurrent_and_key_conflict(tmp_path):
    with new_client(tmp_path) as client:
        base = f"/api/v1/assessments/{assessment(client)}"
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: client.post(base + "/copies", headers=HEADERS, json={}), range(4)))
        assert all(response.status_code == 200 for response in results)
        ids = {response.json()["id"] for response in results}
        assert len(ids) == 1
    with new_client(tmp_path) as client:
        assert client.post(base + "/copies", headers=HEADERS, json={}).json()["id"] in ids
        assert client.post(base + "/copies", headers=HEADERS, json={"attempt": 2}).status_code == 409
        new = client.post(base + "/copies", headers={"Idempotency-Key": "operation-distincte"}, json={})
        assert new.status_code == 200 and new.json()["id"] not in ids
        assert len(client.get(base).json()["copies"]) == 2
        with client.app.state.store.transaction(write=True) as conn:
            conn.execute("DELETE FROM copy_revision WHERE copy_id=?", (next(iter(ids)),))
            conn.execute("DELETE FROM submission WHERE id=?", (next(iter(ids)),))
        assert client.post(base + "/copies", headers=HEADERS, json={}).status_code == 410


def test_upload_replay_refinds_original_job_even_after_worker_publication(tmp_path):
    files = {"file": ("lot.pdf", multi_pdf(), "application/pdf")}
    with new_client(tmp_path) as client:
        base = f"/api/v1/assessments/{assessment(client)}/upload"
        first = client.post(base, files=files, headers=HEADERS)
        assert first.status_code == 202
        store = client.app.state.store
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
    with new_client(tmp_path) as client:
        second = client.post(base, files=files, headers=HEADERS)
        assert second.status_code == 202
        assert second.json()["id"] == first.json()["id"]
        assert second.json()["state"] == "succeeded"
        assert client.post(base, files={"file": ("different.pdf", b"autre", "application/pdf")},
                           headers=HEADERS).status_code == 409
        assert client.post(base, files=files).status_code == 409
        assert len(client.get("/api/v1/jobs").json()) == 1


def test_csv_key_rejects_different_content_without_recording_personal_response(tmp_path):
    with new_client(tmp_path) as client:
        base = "/api/v1/students/import"
        original = {"csv": "student_id;nom;prenom;classe\n001;Fictif;Camille;G1", "year": "2026-2027"}
        assert client.post(base, json=original, headers=HEADERS).status_code == 200
        different = {**original, "csv": original["csv"].replace("G1", "G2")}
        assert client.post(base, json=different, headers=HEADERS).status_code == 409
        with client.app.state.store.transaction() as conn:
            receipt = tuple(conn.execute("SELECT * FROM mutation_receipt").fetchone())
            assert "Camille" not in repr(receipt)
