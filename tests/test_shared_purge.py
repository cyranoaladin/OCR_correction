import hashlib
import subprocess

import pytest

from atelier.backup import BackupError, create_backup, restore_backup
from atelier.copies import CopyPatch, current, patch_copy
from atelier.documents import prepare_upload
from atelier.store import Store, dump, load
from atelier.worker import apply_import

from test_privacy import archive, final_copy, make_class, scans
from test_purge import api


@pytest.fixture(params=["pdf", "zip"])
def shared_source(request, tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path / "registre"))
    store = Store(tmp_path / "fictif")
    store.init()
    assessment, left, right = make_class(store)
    kind = request.param
    raw = (scans("Page alpha", "Page beta") if kind == "pdf"
           else archive(alpha=scans("Page alpha"), beta=scans("Page beta")))
    records = prepare_upload(f"fictif.{kind}", raw, store.blobs)
    original = hashlib.sha256(raw).hexdigest()
    with store.transaction(write=True) as conn:
        imported = apply_import(conn, assessment, records, "scan")
        pages = imported["page_ids"]
        conn.execute("""INSERT INTO job(kind,target,fingerprint,payload,state,result,created_at,updated_at)
            VALUES ('import',?,'fictif',?,'succeeded',?,'2026-11-21','2026-11-21')""",
                     (assessment, dump({"digest": original}), dump(imported)))
        cut = final_copy(conn, assessment, left, pages[0], "LECTURE_ALPHA")
        kept = final_copy(conn, assessment, right, pages[1], "LECTURE_BETA")
    return store, assessment, left, right, pages, cut, kept, original, raw


def test_shared_dissociation_preserves_other_dossier_and_discloses_raw_residue(shared_source, tmp_path):
    store, assessment, left, right, pages, cut, kept, original, raw = shared_source
    identity = tmp_path / "identity.agekey"
    subprocess.run(["age-keygen", "-o", str(identity)], capture_output=True, check=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
    old = tmp_path / "avant.age"
    create_backup(store, recipient, old)
    client = api(store)
    privacy = f"/api/v1/students/{left}/privacy"
    keep_copy = f"/api/v1/copies/{kept['copy']['id']}"
    with store.transaction() as conn:
        previous_other = current(conn, kept["copy"]["id"])
        previous_file = dict(conn.execute("""SELECT f.* FROM source_file f
            JOIN source_page p ON p.file_id=f.id WHERE p.id=?""", (pages[1],)).fetchone())
        target_page_digest = conn.execute("SELECT digest FROM source_page WHERE id=?", (pages[0],)).fetchone()[0]
    response = client.get(privacy + "/impact")
    assert response.status_code == 200
    impact = response.json()
    assert impact["deletion_available"] is False and impact["preview_token"] is None
    assert impact["dissociation_available"] and impact["dissociation_token"]
    assert {item["sha256"] for item in impact["retained_files"]} == {original}
    token = impact["dissociation_token"]
    assert client.post(privacy + "/purge", json={"preview_token": token, "acknowledge_external": True}).status_code == 409
    assert client.post(privacy + "/dissociate", json={"preview_token": token,
                                                    "acknowledge_external": True}).status_code == 422
    receipt = client.post(privacy + "/dissociate", json={"preview_token": token, "acknowledge_external": True,
                                                       "acknowledge_retained_source": True})
    assert receipt.status_code == 200, receipt.text
    result = receipt.json()
    assert result["status"] == "dissocié"
    assert not result["cleanup_pending"]
    assert {item["sha256"] for item in result["retained_files"]} == {original}
    assert (store.blobs / original).read_bytes() == raw
    assert not (store.blobs / target_page_digest).exists()
    assert client.get(privacy + "/export").status_code == 404
    assert client.get(f"/api/v1/copies/{cut['copy']['id']}/export").status_code == 404
    assert client.get(f"/api/v1/pages/{pages[0]}/image").status_code == 404
    assert client.get(keep_copy + "/export").status_code == 200
    assert client.get(f"/api/v1/pages/{pages[1]}/image").status_code == 200
    assert client.get(f"/api/v1/students/{right}/privacy/impact").json()["deletion_available"]
    extension = "pdf" if raw.startswith(b"%PDF") else "zip"
    upload = f"/api/v1/assessments/{assessment}/upload"
    repeated = client.post(upload, files={"file": (f"renommage.{extension}", raw, "application/octet-stream")})
    assert repeated.status_code == 409 and "dissoci" in repeated.text
    unrelated = client.post(upload, files={"file": ("autre.pdf", scans("Page sans lien"), "application/pdf")})
    assert unrelated.status_code == 202
    csv = client.get(f"/api/v1/assessments/{assessment}/export?format=csv").text
    assert "Fictif-Un" not in csv and "Fictif-Deux" in csv
    with store.transaction() as conn:
        after = current(conn, kept["copy"]["id"])
        assert after == previous_other
        preserved = conn.execute("SELECT * FROM source_file WHERE id=?", (previous_file["id"],)).fetchone()
        assert dict(preserved) == previous_file
        imported = load(conn.execute("SELECT result FROM job WHERE kind='import'").fetchone()[0])
        assert imported["page_ids"] == [pages[1]]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(old, identity, tmp_path / "interdite")
    assert not (tmp_path / "interdite").exists()
    fresh = tmp_path / "apres.age"
    create_backup(store, recipient, fresh)
    target = tmp_path / "restauree"
    restore_backup(fresh, identity, target)
    restored = Store(target)
    with restored.transaction() as conn:
        assert current(conn, kept["copy"]["id"]) == previous_other
        assert conn.execute("SELECT id FROM student WHERE id=?", (left,)).fetchone() is None
    assert (restored.blobs / original).read_bytes() == raw
    again = api(restored).post(upload, files={"file": (f"renommage.{extension}", raw, "application/octet-stream")})
    assert again.status_code == 409 and "dissoci" in again.text


def test_dissociation_remains_blocked_when_a_shared_copy_contains_historical_data_of_another_student(
    shared_source,
):
    store, _, left, right, _, cut, kept, _, _ = shared_source
    with store.transaction(write=True) as conn:
        keep_id = kept["copy"]["id"]
        recipient = current(conn, keep_id)["copy"]
        patch_copy(conn, keep_id, CopyPatch(version=recipient["version"], student_id=None))
        cut_id = cut["copy"]["id"]
        former = current(conn, cut_id)["copy"]
        patch_copy(conn, cut_id, CopyPatch(version=former["version"], student_id=right))
    client = api(store)
    path = f"/api/v1/students/{right}/privacy"
    impact = client.get(path + "/impact").json()
    assert "reassigned_copy" in {item["code"] for item in impact["blockers"]}
    assert not impact["deletion_available"]
    assert impact["dissociation_available"] is False and impact["dissociation_token"] is None
    failed = client.post(path + "/dissociate", json={"preview_token": "a" * 64,
                                                     "acknowledge_external": True,
                                                     "acknowledge_retained_source": True})
    assert failed.status_code == 409
