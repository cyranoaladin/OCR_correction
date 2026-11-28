from concurrent.futures import ThreadPoolExecutor
import json
import subprocess

import pytest

from atelier.backup import BackupError, create_backup, restore_backup
from atelier.jobs import claim, recover
from atelier.purge_registry import registry_location
from atelier.school import CsvInput, import_csv
from atelier.store import Store
from atelier.worker import process
from test_pap import SOURCE_PDF
from test_receipts import browser


def setup(tmp_path):
    store = Store(tmp_path / "data")
    store.init()
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\nPQ1;PERSONNE;Fictive;Groupe", year="2026-2027"))
        student = conn.execute("SELECT id FROM student").fetchone()["id"]
    return store, student


def submit(client, student, *, key="pap-queue-simple-fictif", raw=None, provenance="PROVENANCE-PRIVEE-FICTIVE"):
    return client.post("/api/v1/pap/1/documents/prepare",
        files={"source": ("FICHIER-PRIVE.pdf", raw if raw is not None else SOURCE_PDF, "application/pdf")},
        data={"kind": "pap", "provenance": provenance, "candidate": str(student)},
        headers={"Idempotency-Key": key})


def next_job(store):
    with store.transaction(write=True) as conn:
        return claim(conn)


def test_private_upload_is_durable_idempotent_and_absent_from_general_routes(tmp_path):
    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        queued = submit(client, student)
        assert queued.status_code == 202, queued.text
        ref = queued.json()["id"]
        assert queued.json()["state"] == "queued"
        assert not client.get(f"/api/v1/pap/1/students/{student}").json()["documents"]
        assert submit(client, student).json()["id"] == ref
        assert submit(client, student, provenance="Autre provenance.").status_code == 409
        assert client.get("/api/v1/jobs").json() == []
        assert client.get("/api/v1/state").json()["jobs"] == []
        assert client.get(f"/api/v1/pap/999/tasks/{ref}").status_code == 404
        assert client.get(f"/api/v1/pap/1/tasks/{ref}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403

    job = next_job(store)
    assert job["kind"] == "pap_import" and job["provider"] is None and job["target"] is None
    assert all(marker not in json.dumps(job) for marker in ("FICHIER-PRIVE", "PROVENANCE-PRIVEE", "MARQUEUR-SOURCE"))
    with browser(store) as client:
        client.get("/")
        for suffix in ("", "/receipts"):
            assert client.get(f"/api/v1/jobs/{job['id']}{suffix}").status_code == 404
        assert client.post(f"/api/v1/jobs/{job['id']}/control", json={"action": "cancel"}).status_code == 404
        process(store, job)
        result = client.get(f"/api/v1/pap/1/tasks/{ref}").json()
        assert result["state"] == "succeeded"
        assert result["document_id"]
        assert submit(client, student).json()["id"] == ref
        assert len(client.get(f"/api/v1/pap/1/students/{student}").json()["documents"]) == 1
        with store.transaction() as conn:
            assert tuple(conn.execute("SELECT original,input FROM pap_task WHERE reference=?", (ref,)).fetchone()) == (None, None)
            assert not conn.execute("SELECT count(*) FROM source_file").fetchone()[0]


def test_cancelled_input_is_erased_and_replay_returns_terminal_task(tmp_path):
    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        ref = submit(client, student).json()["id"]
        stopped = client.post(f"/api/v1/pap/1/tasks/{ref}/control", json={"action": "cancel"})
        assert stopped.status_code == 200 and stopped.json()["state"] == "cancelled"
        assert submit(client, student).json()["state"] == "cancelled"
        assert next_job(store) is None
    with store.transaction() as conn:
        assert tuple(conn.execute("SELECT original,input FROM pap_task WHERE reference=?", (ref,)).fetchone()) == (None, None)
        assert not conn.execute("SELECT count(*) FROM pap_document").fetchone()[0]
    assert b"PROVENANCE-PRIVEE-FICTIVE" not in store.db.read_bytes()


def test_recovery_invalidates_stale_claim_without_double_publication(tmp_path):
    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        ref = submit(client, student).json()["id"]
    stale = next_job(store)
    with store.transaction(write=True) as conn:
        recover(conn, all_running=True)
    current = next_job(store)
    assert current["id"] == stale["id"] and current["attempt"] > stale["attempt"]
    process(store, stale)
    with store.transaction() as conn:
        assert conn.execute("SELECT state FROM job WHERE id=?", (current["id"],)).fetchone()[0] == "running"
        assert conn.execute("SELECT count(*) FROM pap_document").fetchone()[0] == 0
    process(store, current)
    process(store, stale)
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM pap_document").fetchone()[0] == 1
        assert tuple(conn.execute("SELECT original,input FROM pap_task WHERE reference=?", (ref,)).fetchone()) == (None, None)


def test_purge_of_queued_private_input_blocks_predecessor_archive_restore(tmp_path):
    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        job_ref = submit(client, student).json()["id"]
        key = tmp_path / "fictive.age"
        archive = tmp_path / "avant.age"
        subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
        recipient = subprocess.check_output(["age-keygen", "-y", str(key)], text=True).strip()
        report = create_backup(store, recipient, archive)
        restore_path = tmp_path / "restauration-synthetique"
        assert restore_backup(archive, key, restore_path, registry=registry_location(store.root)) == report
        restored = Store(restore_path)
        recovered = next_job(restored)
        process(restored, recovered)
        with restored.transaction() as conn:
            assert conn.execute("SELECT original FROM pap_document").fetchone()[0] == SOURCE_PDF
        impact = client.get(f"/api/v1/students/{student}/privacy/impact").json()
        assert impact["deletion_available"], impact["blockers"]
        assert impact["counts"]["pap_tasks"] == 1
        erased = client.post(f"/api/v1/students/{student}/privacy/purge", json={
            "preview_token": impact["preview_token"], "acknowledge_external": True,
        })
        assert erased.status_code == 200, erased.text
        assert client.get(f"/api/v1/pap/1/tasks/{job_ref}").status_code == 404
        assert submit(client, student).status_code == 410
        assert next_job(store) is None
        assert b"MARQUEUR-SOURCE-PAP-FICTIF" not in store.db.read_bytes()
        with pytest.raises(BackupError):
            restore_backup(archive, key, tmp_path / "refus", registry=registry_location(store.root))


def test_cancel_during_preparation_removes_staging_and_never_publishes(tmp_path, monkeypatch):
    from atelier import pap_jobs

    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        ref = submit(client, student).json()["id"]
        worker = next_job(store)

        def interrupted(name, raw, directory, *, check_pending, **options):
            (directory / "source-fictive.pdf").write_bytes(raw)
            impact = client.get(f"/api/v1/students/{student}/privacy/impact").json()
            assert not impact["deletion_available"]
            assert any(item["code"] == "active_pap_task" for item in impact["blockers"])
            ack = client.post(f"/api/v1/pap/1/tasks/{ref}/control", json={"action": "cancel"})
            assert ack.status_code == 200 and ack.json()["state"] == "cancelling"
            check_pending()
            pytest.fail("La préparation annulée a continué.")

        monkeypatch.setattr(pap_jobs, "prepare_upload", interrupted)
        process(store, worker)
        view = client.get(f"/api/v1/pap/1/tasks/{ref}").json()
        assert view["state"] == "cancelled"
        assert not list((store.tmp / ".pap-processing").glob("preparation-*"))
        with store.transaction() as conn:
            assert tuple(conn.execute("SELECT original,input FROM pap_task").fetchone()) == (None, None)
            assert conn.execute("SELECT count(*) FROM pap_document").fetchone()[0] == 0


def test_two_concurrent_submissions_of_the_same_key_create_one_private_task(tmp_path):
    store, student = setup(tmp_path)

    def request():
        with browser(store) as client:
            client.get("/")
            outcome = submit(client, student)
            assert outcome.status_code == 202
            return outcome.json()["id"]

    with ThreadPoolExecutor(2) as pool:
        a, b = list(pool.map(lambda _: request(), range(2)))
    assert a == b
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM pap_task").fetchone()[0] == 1


def test_private_ocr_retains_only_current_version_draft_and_runs_no_provider(tmp_path, monkeypatch):
    from atelier import pap_jobs

    store, student = setup(tmp_path)
    monkeypatch.setattr("atelier.pap_routes.ocr_available", lambda: True)
    calls = []

    def ocr(raw, page, dimensions, question):
        calls.append((page, question))
        assert raw.startswith(b"\xff\xd8")
        return [{"text": "MARQUEUR-OCR-PRIVE-FICTIF", "box": [.1, .1, .2, .1]}]

    monkeypatch.setattr(pap_jobs, "read_page", ocr)
    with browser(store) as client:
        client.get("/")
        upload = submit(client, student).json()
        process(store, next_job(store))
        ref = client.get(f"/api/v1/pap/1/tasks/{upload['id']}").json()["document_id"]
        doc = f"/api/v1/pap/1/documents/{ref}"
        route = doc + "/pages/1/ocr/prepare"
        key = {"Idempotency-Key": "pap-file-ocr-example"}
        queued = client.post(route, headers=key)
        assert queued.status_code == 202, queued.text
        task = queued.json()["id"]
        assert client.post(route, headers=key).json()["id"] == task
        job = next_job(store)
        assert job["kind"] == "pap_ocr" and job["provider"] is None
        assert calls == []
        process(store, job)
        result = client.get(f"/api/v1/pap/1/tasks/{task}").json()
        assert result["regions"][0]["text"] == "MARQUEUR-OCR-PRIVE-FICTIF"
        assert calls == [(1, None)]
        assert client.get("/api/v1/jobs").json() == []
        old = client.get(doc).json()["document"]
        changed = client.put(doc + "/review", json={"version": old["version"], "student_id": student,
            "identity_confirmed": True, "reading_confirmed": True})
        assert changed.status_code == 200
        assert client.get(f"/api/v1/pap/1/tasks/{task}").status_code == 410
        with store.transaction() as conn:
            assert tuple(conn.execute("SELECT input,draft FROM pap_task WHERE reference=?", (task,)).fetchone()) == (None, None)
        assert client.get(doc + "/pages/1/ocr/task").json()["task"] is None


def test_terminal_publication_has_no_private_staging_before_release_for_purge(tmp_path, monkeypatch):
    from atelier import pap_jobs

    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        assert submit(client, student).status_code == 202
    original = pap_jobs.transition

    def checked(conn, identifier, state, **results):
        if state == "succeeded":
            assert not list((store.tmp / ".pap-processing").glob("preparation-*"))
        return original(conn, identifier, state, **results)

    monkeypatch.setattr(pap_jobs, "transition", checked)
    process(store, next_job(store))


def test_failed_confined_rendering_discards_the_private_payload(tmp_path):
    store, student = setup(tmp_path)
    with browser(store) as client:
        client.get("/")
        queued = submit(client, student, raw=b"%PDF-1.5\nMARQUEUR-PDF-INVALIDE-FICTIF").json()
        process(store, next_job(store))
        failed = client.get(f"/api/v1/pap/1/tasks/{queued['id']}").json()
        assert failed["state"] == "failed" and "document_id" not in failed
        with store.transaction() as conn:
            assert tuple(conn.execute("SELECT original,input,draft FROM pap_task").fetchone()) == (None, None, None)
            assert conn.execute("SELECT count(*) FROM pap_document").fetchone()[0] == 0
        assert not list((store.tmp / ".pap-processing").glob("preparation-*"))
        assert b"MARQUEUR-PDF-INVALIDE-FICTIF" not in store.db.read_bytes()


def test_distinct_keys_do_not_duplicate_an_identical_private_document(tmp_path):
    store, student = setup(tmp_path)
    keys = ["clique-fictif-onglet-un", "clique-fictif-onglet-deux"]
    with browser(store) as first, browser(store) as second:
        first.get("/")
        second.get("/")
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [pool.submit(submit, client, student, key=key)
                           for client, key in zip([first, second], keys, strict=True)]
            responses = [submission.result(timeout=10) for submission in submissions]
        assert [response.status_code for response in responses] == [202, 202]
        ref = responses[0].json()["id"]
        assert responses[1].json()["id"] == ref
        process(store, next_job(store))
    with browser(store) as restarted:
        restarted.get("/")
        assert submit(restarted, student, key="autre-onglet-fictif").json()["id"] == ref
        assert next_job(store) is None
        assert len(restarted.get(f"/api/v1/pap/1/students/{student}").json()["documents"]) == 1
        legitimate = submit(restarted, student, key="nouvelle-reception-fictive", provenance="Autre provenance.")
        assert legitimate.status_code == 202 and legitimate.json()["id"] != ref
