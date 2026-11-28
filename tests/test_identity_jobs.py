import pytest

from atelier.copies import CopyPatch, get_copy, patch_copy
from atelier.jobs import claim
from atelier.worker import process
from test_identity_proposals import identity_copy, route
from test_receipts import browser


def test_identity_job_replays_and_keeps_candidates_in_the_scoped_result(tmp_path):
    store, copy, page, other = identity_copy(tmp_path)
    endpoint = route(copy, page) + "/jobs"
    with browser(store) as first:
        assert first.post(endpoint, json={"version": 1, "workspace": 1}).status_code == 403
        first.get("/api/v1/health")
        sent = first.post(endpoint, json={"version": 1, "workspace": 1}, headers={"Idempotency-Key": "masque-fictif-001"})
        assert sent.status_code == 202, sent.text
        key = sent.json()["id"]
        assert first.get(f"{endpoint}/{key}?workspace=1").json()["state"] == "queued"
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
    with browser(store) as restarted:
        assert restarted.get(f"{endpoint}/{key}?workspace=1").status_code == 403
        restarted.get("/api/v1/health")
        state = restarted.get(f"{endpoint}/{key}?workspace=1").json()
        assert state["state"] == "succeeded"
        assert state["result"]["candidate_ids"] == [1, 2] and state["result"]["added_masks"] == 2
        assert "TEXTE NON DECLARE" not in str(state)
        assert "candidate_ids" not in restarted.get(f"/api/v1/jobs/{key}").text
        assert restarted.get(f"{endpoint}/{key}?workspace=2").status_code == 404
        assert restarted.get(f"{route(copy, other)}/jobs/{key}?workspace=1").status_code == 404
        replay = restarted.post(endpoint, json={"version": 1, "workspace": 1}, headers={"Idempotency-Key": "masque-fictif-001"})
        assert replay.status_code == 202 and replay.json()["id"] == key
        assert restarted.post(endpoint, json={"version": 2, "workspace": 1}, headers={"Idempotency-Key": "masque-fictif-001"}).status_code == 409


@pytest.mark.parametrize("interrupt", ["version", "cancel"])
def test_identity_job_does_not_publish_suggestions_after_an_interruption(tmp_path, monkeypatch, interrupt):
    from atelier import identity_routes
    from atelier.jobs import control

    store, copy, page, other = identity_copy(tmp_path)
    endpoint = route(copy, page) + "/jobs"

    def during_ocr(*_):
        with store.transaction(write=True) as conn:
            if interrupt == "cancel":
                assert control(conn, pending["id"], "cancel")["state"] == "cancelling"
            else:
                patch_copy(conn, copy, CopyPatch(version=1, feedback="Retouche fictive concurrente"))
        return [{"text": "FICTIF Camille - 001", "box": [.1, .1, .32, .06]}]

    monkeypatch.setattr(identity_routes, "read_page", during_ocr)
    with browser(store) as client:
        client.get("/api/v1/health")
        pending = client.post(endpoint, json={"version": 1, "workspace": 1}).json()
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        state = client.get(f"{endpoint}/{pending['id']}?workspace=1").json()
        assert state["state"] == ("cancelled" if interrupt == "cancel" else "failed")
        assert not state["result"]
        with store.transaction() as conn:
            assert not get_copy(conn, copy)["masks"]


def test_purge_of_a_candidate_redacts_old_suggestions_without_touching_another_copy(tmp_path, monkeypatch):
    from atelier import identity_routes

    store, copy, page, _ = identity_copy(tmp_path)
    endpoint = route(copy, page) + "/jobs"
    monkeypatch.setattr(identity_routes, "read_page", lambda *_: [
        {"text": "FICTIF Camille - 001", "box": [.1, .1, .32, .05]},
        {"text": "BIBLIO Alex - 002", "box": [.1, .2, .32, .05]},
    ])
    with browser(store) as client:
        client.get("/api/v1/health")
        queued = client.post(endpoint, json={"version": 1, "workspace": 1}).json()["id"]
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        ready = client.get(f"{endpoint}/{queued}?workspace=1").json()
        assert ready["result"]["candidate_ids"] == [1, 2]
        before = client.get(f"/api/v1/copies/{copy}").json()["copy"]
        impact = client.get("/api/v1/students/2/privacy/impact").json()
        assert impact["deletion_available"]
        purge = client.post("/api/v1/students/2/privacy/purge", json={
            "preview_token": impact["preview_token"], "acknowledge_external": True,
        })
        assert purge.status_code == 200, purge.text
        redacted = client.get(f"{endpoint}/{queued}?workspace=1").json()["result"]
        assert redacted["candidate_ids"] == [1] and not redacted["multiple"]
        assert all(region["candidate_ids"] == [1] for region in redacted["regions"])
        assert client.get(f"/api/v1/copies/{copy}").json()["copy"] == before


def test_identity_job_is_recovered_without_an_id_and_coalesces_active_requests(tmp_path, monkeypatch):
    from atelier import identity_routes

    store, copy, page, _ = identity_copy(tmp_path)
    endpoint = route(copy, page) + "/jobs"
    latest = endpoint + "/latest?workspace=1"
    monkeypatch.setattr(identity_routes, "read_page", lambda *_: [
        {"text": "FICTIF Camille - 001", "box": [.1, .1, .32, .05]},
    ])
    with browser(store) as first, browser(store) as another:
        assert first.get(latest).status_code == 403
        first.get("/api/v1/health")
        another.get("/api/v1/health")
        assert first.get(latest).json() is None
        key_a, key_b = ({"Idempotency-Key": f"fiction-identite-{letter}"} for letter in "ab")
        payload = {"version": 1, "workspace": 1}
        sent = first.post(endpoint, json=payload, headers=key_a).json()["id"]
        assert another.get(latest).json()["id"] == sent
        assert another.post(endpoint, json=payload, headers=key_b).json()["id"] == sent
        with store.transaction(write=True) as conn:
            assert conn.execute("SELECT count(*) FROM job WHERE kind='identity_detect'").fetchone()[0] == 1
            job = claim(conn)
        process(store, job)
    with browser(store) as reloaded:
        reloaded.get("/api/v1/health")
        ready = reloaded.get(latest).json()
        assert ready["id"] == sent and ready["result"]["candidate_ids"] == [1]
        assert ready["result"]["added_masks"] == 1
        assert reloaded.post(endpoint, json=payload, headers=key_b).json()["id"] == sent
        assert reloaded.get(latest.replace("workspace=1", "workspace=2")).status_code == 404
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE source_page SET rotation=90 WHERE id=?", (page,))
        assert reloaded.get(latest).json() is None
