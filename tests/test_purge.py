import hashlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from atelier.api import create_app
from atelier.backup import BackupError, create_backup, restore_backup
from atelier.documents import prepare_upload, store_blob
from atelier.store import Store, dump
from atelier.worker import apply_import

from test_privacy import final_copy, make_class, scans


@pytest.fixture
def exclusive(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path / "registry"))
    store = Store(tmp_path / "store")
    store.init()
    assessment, left, right = make_class(store)
    records = [prepare_upload(f"copie-{token}.pdf", scans(f"Page isolée {token}"), store.blobs)
               for token in ("alpha", "beta")]
    with store.transaction(write=True) as conn:
        page_a, page_b = [apply_import(conn, assessment, item, "scan")["page_ids"][0] for item in records]
        cut = final_copy(conn, assessment, left, page_a, "TRACE_EFFACEE_ALPHA")
        kept = final_copy(conn, assessment, right, page_b, "TRACE_CONSERVEE_BETA")
        variant = store_blob(store.blobs, b"DERIVE PRIVE")
        conn.execute("""INSERT INTO image_transform(page_id,digest,parameters,geometry,created_at)
                     VALUES (?,?,'{}','{}','2026-11-01')""", (page_a, variant))
        processed = conn.execute("""INSERT INTO job(kind,target,fingerprint,payload,state,charged,result,created_at,updated_at)
            VALUES ('grade',?,'test',?,'succeeded',17,?,'2026-11-01','2026-11-01') RETURNING id""",
                                 (cut["copy"]["id"], dump({"reading": "TRACE_EFFACEE_ALPHA"}),
                                  dump({"comment": "TRACE_EFFACEE_ALPHA"}))).fetchone()[0]
        conn.execute("INSERT INTO job_event(job_id,state,date) VALUES (?,'succeeded','2026-11-01')", (processed,))
    return store, assessment, left, right, cut, kept, variant


def api(store):
    return TestClient(create_app(store.root), base_url="http://127.0.0.1:8765", headers={"X-Atelier": "1"})


def keys(tmp_path):
    identity = tmp_path / "identity.agekey"
    subprocess.run(["age-keygen", "-o", str(identity)], capture_output=True, check=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
    return identity, recipient


def test_purge_requires_current_scope_and_removes_only_exclusive_student(exclusive, tmp_path):
    store, assessment, student, neighbor, cut, kept, variant = exclusive
    cut_id = cut["copy"]["id"]
    kept_id = kept["copy"]["id"]
    path = f"/api/v1/students/{student}/privacy"
    client = api(store)
    impact = client.get(path + "/impact").json()
    assert impact["deletion_available"] and impact["preview_token"]
    assert client.post(path + "/purge", json={"preview_token": impact["preview_token"], "acknowledge_external": False}).status_code == 422
    wrong = {"preview_token": "a" * 64, "acknowledge_external": True}
    assert client.post(path + "/purge", json=wrong).status_code == 409
    assert client.get(f"/api/v1/copies/{cut_id}/export").status_code == 200
    data = {"preview_token": impact["preview_token"], "acknowledge_external": True}
    assert client.post(path + "/purge", json=data, headers={"Origin": "https://tiers.invalid"}).status_code == 403
    downloaded = tmp_path / "deja-transmis.pdf"
    downloaded.write_bytes(client.get(f"/api/v1/copies/{cut_id}/export").content)
    before_budget = client.get("/api/v1/providers").json()["budget"]["used"]
    response = client.post(path + "/purge", json=data)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "supprimé"
    assert response.json()["cleanup_pending"] is False
    assert downloaded.exists()
    assert client.get(path + "/export").status_code == 404
    assert client.get(f"/api/v1/copies/{cut_id}/export").status_code == 404
    assert client.get(f"/api/v1/copies/{kept_id}/export").status_code == 200
    assert client.get(f"/api/v1/students/{neighbor}/privacy/export").status_code == 200
    assert b"Fictif-Un" not in client.get(f"/api/v1/assessments/{assessment}/export?format=csv").content
    assert client.get("/api/v1/providers").json()["budget"]["used"] == before_budget
    assert not (store.blobs / variant).exists()
    assert all(not (store.blobs / item["sha256"]).exists() for item in impact["files"])
    assert b"TRACE_EFFACEE_ALPHA" not in store.db.read_bytes()
    journal = store.db.with_name(store.db.name + "-wal")
    assert not journal.exists() or b"TRACE_EFFACEE_ALPHA" not in journal.read_bytes()
    with store.transaction() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT count(*) FROM assessment").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM student").fetchone()[0] == 1


def test_old_archive_cannot_resurrect_purged_dossier_and_later_archive_restores(exclusive, tmp_path):
    store, _, student, neighbor, _, kept, _ = exclusive
    identity, recipient = keys(tmp_path)
    old_archive = tmp_path / "avant.age"
    fresh_archive = tmp_path / "apres.age"
    create_backup(store, recipient, old_archive)
    with old_archive.open("rb") as encrypted:
        old_digest = hashlib.file_digest(encrypted, "sha256").hexdigest()
    client = api(store)
    path = f"/api/v1/students/{student}/privacy"
    impact = client.get(path + "/impact").json()
    response = client.post(path + "/purge", json={"preview_token": impact["preview_token"], "acknowledge_external": True})
    assert response.status_code == 200, response.text
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(old_archive, identity, tmp_path / "ancienne")
    assert not (tmp_path / "ancienne").exists()
    with old_archive.open("rb") as encrypted:
        assert hashlib.file_digest(encrypted, "sha256").hexdigest() == old_digest
    create_backup(store, recipient, fresh_archive)
    restored = tmp_path / "apres"
    restore_backup(fresh_archive, identity, restored)
    inside = api(Store(restored))
    assert inside.get(path + "/export").status_code == 404
    kept_export = inside.get(f"/api/v1/students/{neighbor}/privacy/export").json()
    record = kept_export["copies"][0]
    assert record["copy"]["regions"][0]["text"] == "TRACE_CONSERVEE_BETA"
    assert record["copy"]["decisions"]["C1"]["points"] == "2"
    assert record["copy"]["annotations"][0]["text"] == "Preuve notée"
    assert record["snapshots"][0]["assessment"]["version"] == kept["assessment"]["version"]
    for item in kept_export["cas"]:
        blob = Store(restored).blobs / item["sha256"]
        assert hashlib.sha256(blob.read_bytes()).hexdigest() == item["sha256"]


def test_archive_requires_original_registry_when_restored_elsewhere(exclusive, tmp_path, monkeypatch):
    store, *_ = exclusive
    identity, recipient = keys(tmp_path)
    archive = tmp_path / "source.age"
    create_backup(store, recipient, archive)
    monkeypatch.setenv("ATELIER_PURGE_REGISTRY", str(tmp_path / "absent-registry"))
    with pytest.raises(BackupError, match="registre"):
        restore_backup(archive, identity, tmp_path / "destination")
    assert not (tmp_path / "destination").exists()


def test_retention_checks_actual_automatic_archives_and_leaves_untracked_files_intact(exclusive, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from atelier import backup
    from atelier.archive_retention import archive_retention
    from atelier.privacy import PrivacySettings, Retention, update_settings

    store, *_ = exclusive
    with store.transaction(write=True) as conn:
        update_settings(conn, PrivacySettings(retention=Retention(backups_days=4)))
    monkeypatch.delenv("ATELIER_BACKUPS", raising=False)
    monkeypatch.delenv("ATELIER_BACKUP_RECIPIENT", raising=False)
    monkeypatch.setattr(backup, "now", lambda: "2026-01-01T15:30:00+00:00")
    store.backup_before_migration(4, 5)
    folder = store.root / "avant-migrations"
    automatic, = folder.glob("migration-4-vers-5-*.age")
    unknown = folder / "migration-1-vers-2-fichier-externe.age"
    unknown.write_bytes(automatic.read_bytes())
    identity = store.config / "cle-migrations.age"
    assert automatic.stat().st_mode & 0o777 == identity.stat().st_mode & 0o777 == 0o600
    assert automatic.read_bytes().startswith(b"age-encryption.org/v1")
    assert identity.parent != automatic.parent
    restore_backup(automatic, identity, tmp_path / "recuperation-migration")
    now = datetime(2026, 1, 7, tzinfo=timezone.utc)
    preview = archive_retention(store, now=now)
    assert preview["eligible"] == [{"path": str(automatic), "kind": "avant-migration",
                                    "created_at": "2026-01-01T15:30:00+00:00"}]
    assert automatic.exists()
    stale = archive_retention(store, token="0" * 64, now=now)
    assert stale["status"] == "aperçu modifié" and automatic.exists()
    report = archive_retention(store, token=preview["token"], now=now)
    assert report["status"] == "traité"
    assert not automatic.exists() and identity.exists() and unknown.exists()


def test_cleanup_after_interruption_is_resumed_on_startup(exclusive, monkeypatch):
    from atelier import privacy
    store, _, student, _, _, _, variant = exclusive
    client = api(store)
    path = f"/api/v1/students/{student}/privacy"
    impact = client.get(path + "/impact").json()
    with monkeypatch.context() as fault:
        fault.setattr(privacy, "finish_cleanup", lambda *_: False)
        response = client.post(path + "/purge", json={"preview_token": impact["preview_token"],
                                                    "acknowledge_external": True})
    assert response.status_code == 200 and response.json()["cleanup_pending"]
    assert (store.blobs / variant).exists()
    assert client.get(path + "/export").status_code == 404
    store.init()
    assert not (store.blobs / variant).exists()


def test_zip_export_uses_no_named_temporary_and_keeps_range_support(exclusive):
    import io
    import zipfile

    store, assessment, *_ = exclusive
    client = api(store)
    before = {path.name for path in store.tmp.iterdir()}
    url = f"/api/v1/assessments/{assessment}/export?format=zip"
    result = client.get(url)
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as packed:
        assert "releve.csv" in packed.namelist()
        assert packed.testzip() is None
    one_chunk = client.get(url, headers={"Range": "bytes=0-3"})
    assert one_chunk.status_code == 206 and one_chunk.content == b"PK\x03\x04"
    assert {path.name for path in store.tmp.iterdir()} == before


def test_legacy_migration_archive_can_be_indexed_after_authenticating_manifest(exclusive, monkeypatch, tmp_path):
    from atelier.archive_retention import register_migration_archive
    from atelier.purge_registry import registry_location

    store, *_ = exclusive
    monkeypatch.delenv("ATELIER_BACKUPS", raising=False)
    monkeypatch.delenv("ATELIER_BACKUP_RECIPIENT", raising=False)
    with store.transaction() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    store.backup_before_migration(version, version + 1)
    registry = registry_location(store.root)
    (registry / "archives.json").unlink()
    saved, = (store.root / "avant-migrations").glob("*.age")
    register_migration_archive(store, saved)
    assert str(saved) in (registry / "archives.json").read_text()
    unrelated = tmp_path / saved.name
    unrelated.write_bytes(saved.read_bytes())
    with pytest.raises(BackupError, match="avant-migrations"):
        register_migration_archive(store, unrelated)
    assert saved.exists() and unrelated.exists()


def test_maintenance_removes_only_old_managed_temporary_exports(exclusive):
    import os
    import zipfile
    from datetime import datetime, timezone
    from atelier.archive_retention import archive_retention
    from atelier.privacy import PrivacySettings, Retention, update_settings

    store, *_ = exclusive
    with store.transaction(write=True) as conn:
        update_settings(conn, PrivacySettings(retention=Retention(exports_days=4)))
    historic = store.tmp / "tmpk0928lq2.zip"
    with zipfile.ZipFile(historic, "w") as archive:
        archive.writestr("releve.csv", "Archive de test")
    historic.chmod(0o600)
    os.utime(historic, (1_000_000_000, 1_000_000_000))
    unrelated = store.tmp / "copie-manuellement-exportee.zip"
    unrelated.write_bytes(historic.read_bytes())
    unrelated.chmod(0o600)
    os.utime(unrelated, (1_000_000_000, 1_000_000_000))
    now = datetime.now(timezone.utc)
    preview = archive_retention(store, now=now)
    assert [item["path"] for item in preview["temporary_exports"]] == [str(historic)]
    assert historic.exists()
    processed = archive_retention(store, token=preview["token"], now=now)
    assert processed["deleted"] == [str(historic)]
    assert not historic.exists() and unrelated.exists()


def test_uncommitted_purge_blocks_restoration_until_same_database_recovers(exclusive, tmp_path, monkeypatch):
    import sqlite3
    from atelier import privacy

    store, _, student, _, _, _, variant = exclusive
    old = tmp_path / "avant.age"
    identity, recipient = keys(tmp_path)
    create_backup(store, recipient, old)
    client = api(store)
    url = f"/api/v1/students/{student}/privacy"
    token = client.get(url + "/impact").json()["preview_token"]

    def fail(*_):
        raise sqlite3.OperationalError("coupure fictive avant commit")

    with monkeypatch.context() as fault:
        fault.setattr(privacy, "_delete_dossier", fail)
        response = client.post(url + "/purge", json={"preview_token": token, "acknowledge_external": True})
    assert response.status_code == 503
    assert client.get(url + "/export").status_code == 200
    assert (store.blobs / variant).exists()
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(old, identity, tmp_path / "interdite")
    store.init()
    restore_backup(old, identity, tmp_path / "autorisée")
    assert (tmp_path / "autorisée" / store.db.name).is_file()


def test_legacy_archive_requires_attestation_and_never_bypasses_known_purge(exclusive, tmp_path):
    from atelier.purge_registry import STORE_KEY
    store, _, student, _, _, _, _ = exclusive
    identity, recipient = keys(tmp_path)
    legacy = tmp_path / "historique.age"
    with store.transaction(write=True) as conn:
        old = conn.execute("DELETE FROM settings WHERE key=? RETURNING value", (STORE_KEY,)).fetchone()[0]
    create_backup(store, recipient, legacy)
    with store.transaction(write=True) as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES (?,?)", (STORE_KEY, old))
    with pytest.raises(BackupError, match="--legacy-reviewed"):
        restore_backup(legacy, identity, tmp_path / "revue")
    restore_backup(legacy, identity, tmp_path / "revue", legacy_reviewed=True)
    client = api(store)
    url = f"/api/v1/students/{student}/privacy"
    token = client.get(url + "/impact").json()["preview_token"]
    assert client.post(url + "/purge", json={"preview_token": token, "acknowledge_external": True}).status_code == 200
    with pytest.raises(BackupError, match="suppression"):
        restore_backup(legacy, identity, tmp_path / "interdite", legacy_reviewed=True)
