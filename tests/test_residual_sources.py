import hashlib
import io
import sqlite3
import zipfile

import pytest

from atelier.backup import BackupError, create_backup, restore_backup
from atelier.documents import store_blob
from atelier.jobs import claim, enqueue
from atelier.store import audit
from atelier.worker import process

from test_privacy import archive, scans
from test_purge import api, exclusive, keys
from test_shared_erasure import rendered_pages
from test_shared_purge import shared_source


def dissociate(client, student):
    path = f"/api/v1/students/{student}/privacy"
    impact = client.get(path + "/impact").json()
    receipt = client.post(path + "/dissociate", json={"preview_token": impact["dissociation_token"],
        "acknowledge_external": True, "acknowledge_retained_source": True})
    assert receipt.status_code == 200, receipt.text


def test_purge_residual_source_preserves_neighbor_and_advances_restore_registry(shared_source, tmp_path):
    store, _, left, _, pages, _, kept, original, raw = shared_source
    client = api(store)
    dissociate(client, left)
    assert (store.blobs / original).read_bytes() == raw
    identity, recipient = keys(tmp_path)
    with_residue = tmp_path / "apres-dissociation.age"
    create_backup(store, recipient, with_residue)
    neighbor = f"/api/v1/copies/{kept['copy']['id']}"
    prior = client.get(neighbor).json()["copy"]
    pdf = rendered_pages(client.get(neighbor + "/export"))

    path = "/api/v1/privacy/residual-sources"
    report = client.get(path)
    assert report.status_code == 200, report.text
    entry, = report.json()
    assert entry["retired_sources"] == [original]
    assert entry["retained_page_ids"] == [pages[1]]
    assert entry["rasterized_page_ids"] == ([pages[1]] if raw.startswith(b"%PDF") else [])
    assert entry["preview_token"] and not entry["blockers"]
    body = {"preview_token": entry["preview_token"], "acknowledge_external": True}
    route = f"{path}/{entry['id']}/purge"
    assert client.post(route, json=body).status_code == 422
    result = client.post(route, json={**body, "acknowledge_source_changes": True})
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "supprimé" and not result.json()["cleanup_pending"]
    assert client.get(path).json() == []
    assert not (store.blobs / original).exists()
    assert client.get(neighbor).json()["copy"] == prior
    assert rendered_pages(client.get(neighbor + "/export")) == pdf
    new_container = scans("Page alpha", "Page nouvelle")
    denied = client.post(f"/api/v1/assessments/{entry['assessment_id']}/upload",
                         files={"file": ("nouveau.pdf", new_container)})
    assert denied.status_code == 409 and "page non blanche" in denied.text
    assert not (store.blobs / hashlib.sha256(new_container).hexdigest()).exists()
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(with_residue, identity, tmp_path / "interdite")
    fresh = tmp_path / "apres-separation.age"
    create_backup(store, recipient, fresh)
    restore_backup(fresh, identity, tmp_path / "restauree")


def test_residual_source_inventory_reports_blocked_unassigned_pages(shared_source):
    store, _, left, _, pages, _, _, original, raw = shared_source
    client = api(store)
    dissociate(client, left)
    with store.transaction(write=True) as conn:
        conn.execute("DELETE FROM assignment WHERE page_id=?", (pages[1],))
    path = "/api/v1/privacy/residual-sources"
    entry, = client.get(path).json()
    assert entry["blockers"] and entry["preview_token"] is None
    refused = client.post(f"{path}/{entry['id']}/purge", json={"preview_token": "a" * 64,
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert refused.status_code == 409
    assert (store.blobs / original).read_bytes() == raw


def test_residual_source_rechecks_assignment_after_unlocked_preparation(shared_source, monkeypatch):
    from atelier import shared_erasure

    store, _, left, _, pages, _, _, original, raw = shared_source
    client = api(store)
    dissociate(client, left)
    path = "/api/v1/privacy/residual-sources"
    entry, = client.get(path).json()
    actual = shared_erasure.prepare_upload

    def concurrent_assignment_change(*args, **kwargs):
        with sqlite3.connect(store.db, timeout=0.1) as other:
            other.execute("BEGIN IMMEDIATE")
            other.execute("DELETE FROM assignment WHERE page_id=?", (pages[1],))
        return actual(*args, **kwargs)

    monkeypatch.setattr(shared_erasure, "prepare_upload", concurrent_assignment_change)
    outcome = client.post(f"{path}/{entry['id']}/purge", json={"preview_token": entry["preview_token"],
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert outcome.status_code == 409, outcome.text
    assert (store.blobs / original).read_bytes() == raw
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM assignment WHERE page_id=?", (pages[1],)).fetchone()[0] == 0


@pytest.mark.parametrize("reuse", ["included_file", "rejected_member", "prepared_page"])
def test_purged_content_is_rejected_before_local_import_publication(shared_source, reuse):
    store, assessment, left, _, pages, _, _, original, raw = shared_source
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    impact = client.get(path + "/impact").json()["shared_purge"]
    with store.transaction() as conn:
        discarded = conn.execute("SELECT digest FROM source_page WHERE id=?", (pages[0],)).fetchone()[0]
    erased = client.post(path + "/purge-shared", json={"preview_token": impact["preview_token"],
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert erased.status_code == 200, erased.text

    nested_pdf = raw if raw.startswith(b"%PDF") else scans("Page alpha")
    if reuse == "included_file":
        payload, filename = archive(reimport=nested_pdf), "reconditionne.zip"
    elif reuse == "rejected_member":
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as packed:
            packed.writestr("ancien-pdf.dat", nested_pdf)
            packed.writestr("page-admise.pdf", scans("Page nouvelle"))
        payload, filename = data.getvalue(), "extension-non-prise-en-charge.zip"
    else:
        payload, filename = scans("Page alpha", "Page nouvelle"), "presentation-differente.pdf"
    incoming = hashlib.sha256(payload).hexdigest()
    assert incoming != original
    with store.transaction() as conn:
        jobs_before = conn.execute("SELECT count(*) FROM job").fetchone()[0]
    before = set(store.blobs.iterdir())
    refused = client.post(f"/api/v1/assessments/{assessment}/upload", files={"file": (filename, payload)})
    assert refused.status_code == 409, refused.text
    assert "purge" in refused.json()["detail"]
    assert not (store.blobs / incoming).exists()
    assert set(store.blobs.iterdir()) == before
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == jobs_before
        assert conn.execute("SELECT count(*) FROM source_page").fetchone()[0] == 1
    assert not (store.blobs / discarded).exists()

    if reuse == "prepared_page":
        reference = f"/api/v1/assessments/{assessment}/documents"
        rejected_reference = client.post(reference, data={"kind": "reference"}, files={"file": (filename, payload)})
        assert rejected_reference.status_code == 409 and "page non blanche" in rejected_reference.text
        assert set(store.blobs.iterdir()) == before
        neighbor = scans("Page beta", "Page nouvelle")
        accepted = client.post(f"/api/v1/assessments/{assessment}/upload", files={"file": ("voisin.pdf", neighbor)})
        assert accepted.status_code == 202, accepted.text
        accepted_reference = client.post(reference, data={"kind": "reference"}, files={"file": ("voisin.pdf", neighbor)})
        assert accepted_reference.status_code == 202, accepted_reference.text


def test_preexisting_pending_import_cannot_publish_derivatives_of_purged_content(shared_source):
    store, assessment, left, _, pages, _, _, original, raw = shared_source
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    impact = client.get(path + "/impact").json()["shared_purge"]
    with store.transaction() as conn:
        discarded = conn.execute("SELECT digest FROM source_page WHERE id=?", (pages[0],)).fetchone()[0]
    erased = client.post(path + "/purge-shared", json={"preview_token": impact["preview_token"],
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert erased.status_code == 200, erased.text
    payload = scans("Page alpha", "Page nouvelle")
    legacy = store_blob(store.blobs, payload)
    with store.transaction(write=True) as conn:
        queued = enqueue(conn, "import", assessment, {"name": "flux-historique.pdf", "digest": legacy, "document_kind": "scan"})
        job = claim(conn)
        assert job["id"] == queued["id"]
    process(store, job)
    with store.transaction() as conn:
        result = conn.execute("SELECT state,error FROM job WHERE id=?", (job["id"],)).fetchone()
        assert result["state"] == "failed"
        assert "purge" in result["error"]
        assert conn.execute("SELECT count(*) FROM source_page").fetchone()[0] == 1
    assert not (store.blobs / discarded).exists()
    assert (store.blobs / legacy).read_bytes() == payload


def test_shared_purge_removes_only_target_copy_audit_entries(shared_source):
    store, _, left, _, _, cut, kept, _, _ = shared_source
    removed, retained = cut["copy"]["id"], kept["copy"]["id"]
    with store.transaction(write=True) as conn:
        for copy_id in (removed, retained):
            audit(conn, "restauration de décision", copy_id, {"restored_version": 2, "criterion_id": "C1"})
            audit(conn, "région délimitée sur aperçu", copy_id, {"region": "R1", "variant_id": copy_id})
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    impact = client.get(path + "/impact").json()["shared_purge"]
    erased = client.post(path + "/purge-shared", json={"preview_token": impact["preview_token"],
        "acknowledge_external": True, "acknowledge_source_changes": True})
    assert erased.status_code == 200, erased.text
    with store.transaction() as conn:
        entries = conn.execute("""SELECT entity FROM audit WHERE kind IN (
            'restauration de décision','région délimitée sur aperçu') ORDER BY id""").fetchall()
    assert [row[0] for row in entries] == [retained, retained]


def test_exclusive_purge_records_retired_sources_and_prepared_pages(exclusive):
    store, assessment, left, _, _, _, _ = exclusive
    client = api(store)
    path = f"/api/v1/students/{left}/privacy"
    impact = client.get(path + "/impact").json()
    erased = client.post(path + "/purge", json={"preview_token": impact["preview_token"],
                                             "acknowledge_external": True})
    assert erased.status_code == 200, erased.text

    upload = f"/api/v1/assessments/{assessment}/upload"
    reference = f"/api/v1/assessments/{assessment}/documents"
    source = scans("Page isolée alpha")
    denied_source = client.post(upload, files={"file": ("ancien-original.pdf", source)})
    assert denied_source.status_code == 409 and "supprimé" in denied_source.text
    reused = scans("Page isolée alpha", "Page nouvelle")
    denied_page = client.post(reference, data={"kind": "reference"}, files={"file": ("corrige.pdf", reused)})
    assert denied_page.status_code == 409 and "page non blanche" in denied_page.text
    neighbor = scans("Page isolée beta", "Page nouvelle")
    accepted = client.post(reference, data={"kind": "reference"}, files={"file": ("voisin.pdf", neighbor)})
    assert accepted.status_code == 202, accepted.text
