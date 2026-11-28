import sys
import errno
import hashlib
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest

from atelier import documents
from atelier.backup import _references
from atelier.jobs import claim, control, enqueue, recover
from atelier.publication import publication, publish, recover_publications
from atelier.store import load
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_documents import scan_pdf


def import_job(tmp_path):
    store, _, _ = assigned_copy(tmp_path)
    source = scan_pdf()
    digest = documents.store_blob(store.blobs, source)
    with store.transaction(write=True) as conn:
        assessment = conn.execute("SELECT id FROM assessment").fetchone()[0]
        enqueue(conn, "import", assessment, {"name": "autre-lot.pdf", "digest": digest, "document_kind": "scan"})
        return store, claim(conn), set(store.blobs.iterdir())


@pytest.mark.parametrize(("action", "terminal"), [("cancel", "cancelled"), ("pause", "paused")])
def test_import_control_interrupts_worker_before_render_completes(tmp_path, monkeypatch, action, terminal):
    store, task, original = import_job(tmp_path)
    command = documents._sandbox_command
    entered = tmp_path / "parser-entered"
    finished = tmp_path / "parser-finished-delay"

    def delayed_command(*args, **kwargs):
        return [sys.executable, "-c",
                "import os,sys,time; from pathlib import Path;"
                "Path(sys.argv[1]).touch(); time.sleep(1.5); Path(sys.argv[2]).touch();"
                "os.execv(sys.argv[3], sys.argv[3:])",
                str(entered), str(finished), *command(*args, **kwargs)]

    monkeypatch.setattr(documents, "_sandbox_command", delayed_command)
    request = []

    def interrupt():
        deadline = time.monotonic() + 5
        while not entered.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        if entered.exists():
            with store.transaction(write=True) as conn:
                request.append(control(conn, task["id"], action)["state"])

    requester = threading.Thread(target=interrupt)
    requester.start()
    process(store, task)
    requester.join(timeout=6)
    assert request == ["cancelling" if action == "cancel" else "pausing"]
    assert not finished.exists()
    with store.transaction() as conn:
        assert conn.execute("SELECT state FROM job WHERE id=?", (task["id"],)).fetchone()[0] == terminal
    assert set(store.blobs.iterdir()) == original


def test_cancel_during_manifest_validation_leaves_no_published_derivatives(tmp_path, monkeypatch):
    store, task, original = import_job(tmp_path)
    read_staged = documents._read_staged

    def cancel_after_render(path, maximum):
        data = read_staged(path, maximum)
        if path.name == "result.json":
            with store.transaction(write=True) as conn:
                assert control(conn, task["id"], "cancel")["state"] == "cancelling"
        return data

    monkeypatch.setattr(documents, "_read_staged", cancel_after_render)
    process(store, task)
    with store.transaction() as conn:
        assert conn.execute("SELECT state FROM job WHERE id=?", (task["id"],)).fetchone()[0] == "cancelled"
    assert set(store.blobs.iterdir()) == original


def test_import_enospc_after_first_link_does_not_abandon_derivative(tmp_path, monkeypatch):
    store, task, before = import_job(tmp_path)
    original = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in before}
    link = Path.hardlink_to
    created = []

    def fail_after_link(destination, source):
        if destination.parent == store.blobs and not destination.exists():
            if created:
                raise OSError(errno.ENOSPC, "Espace indisponible injecté")
            link(destination, source)
            created.append(destination.name)
        else:
            link(destination, source)

    with store.transaction() as conn:
        refs_before = _references(conn)
        pages_before = conn.execute("SELECT count(*) FROM source_page").fetchone()[0]
    monkeypatch.setattr(Path, "hardlink_to", fail_after_link)
    process(store, task)
    assert len(created) == 1
    with store.transaction() as conn:
        found = conn.execute("SELECT state, error FROM job WHERE id=?", (task["id"],)).fetchone()
        assert found["state"] == "failed" and "espace disque" in found["error"]
        assert _references(conn) == refs_before
        assert conn.execute("SELECT count(*) FROM source_page").fetchone()[0] == pages_before
    assert {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in store.blobs.iterdir()} == original


def test_restart_abandons_link_with_no_commit_and_retry_is_unique(tmp_path):
    store, task, before = import_job(tmp_path)
    bytes_before = {path: path.read_bytes() for path in before}
    child = """
import os
import signal
import sys
from pathlib import Path
from atelier.store import Store, one
from atelier.worker import process
store = Store(sys.argv[1])
with store.transaction() as conn:
    job = one(conn, 'SELECT * FROM job WHERE id=?', (int(sys.argv[2]),))
link = Path.hardlink_to
def interrupt(destination, source):
    link(destination, source)
    if destination.parent == store.blobs:
        os.kill(os.getpid(), signal.SIGKILL)
Path.hardlink_to = interrupt
process(store, job)
"""
    result = subprocess.run([sys.executable, "-c", child, str(store.root), str(task["id"])],
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")},
                            timeout=20, check=False)
    assert result.returncode == -signal.SIGKILL
    with store.transaction(write=True) as conn:
        assert conn.execute("SELECT state FROM job WHERE id=?", (task["id"],)).fetchone()[0] == "running"
        assert control(conn, task["id"], "cancel")["state"] == "cancelling"
        before_pages = conn.execute("SELECT count(*) FROM source_page").fetchone()[0]
        assert all(path.name not in _references(conn) for path in set(store.blobs.iterdir()) - before)
    assert len(set(store.blobs.iterdir()) - before) == 2  # un alias publié et son dossier d’intention
    recover_publications(store)
    with store.transaction(write=True) as conn:
        recover(conn, all_running=True)
        assert conn.execute("SELECT state FROM job WHERE id=?", (task["id"],)).fetchone()[0] == "cancelled"
        assert conn.execute("SELECT count(*) FROM source_page").fetchone()[0] == before_pages
    recover_publications(store)
    assert {path: path.read_bytes() for path in store.blobs.iterdir()} == bytes_before

    with store.transaction(write=True) as conn:
        retry = control(conn, task["id"], "retry")
        claimed = claim(conn)
        assert claimed["id"] == retry["id"]
    process(store, claimed)
    recover_publications(store)
    with store.transaction(write=True) as conn:
        assert conn.execute("SELECT state FROM job WHERE id=?", (retry["id"],)).fetchone()[0] == "succeeded"
        assert conn.execute("SELECT count(*) FROM source_file WHERE digest=?",
                            (load(task["payload"])["digest"],)).fetchone()[0] == 1
        assert claim(conn) is None
        assert {path.name for path in store.blobs.iterdir()} == _references(conn)


def test_cleanup_resume_protects_active_and_shared_historical_files(tmp_path, monkeypatch):
    from atelier import publication as storage
    from atelier.store import dump, load

    store, _, before = import_job(tmp_path)
    shared = next(iter(before))
    original = shared.read_bytes()
    historic = "Ancienne page fictive référencée seulement par une révision.".encode()
    lost = "Dérivé fictif jamais confirmé.".encode()
    cleanup = storage.shutil.rmtree

    def interrupted(path):
        if path.name == "data":
            raise OSError(errno.EACCES, "Nettoyage interrompu")
        cleanup(path)

    with publication(store, "demo") as staged:
        assert documents.store_blob(staged, original) == shared.name
        historic_digest = documents.store_blob(staged, historic)
        lost_digest = documents.store_blob(staged, lost)
        with store.transaction(write=True) as conn:
            publish(store.blobs, staged)
        concurrent = threading.Thread(target=recover_publications, args=(store,))
        concurrent.start()
        concurrent.join(timeout=10)
        assert not concurrent.is_alive()
        assert (store.blobs / lost_digest).read_bytes() == lost
        assert staged.is_dir()
        with store.transaction(write=True) as conn:
            row = conn.execute("SELECT rowid, data FROM copy_revision ORDER BY version LIMIT 1").fetchone()
            data = load(row["data"])
            data["pages"].append({"digest": historic_digest})
            conn.execute("UPDATE copy_revision SET data=? WHERE rowid=?", (dump(data), row["rowid"]))
        monkeypatch.setattr(storage.shutil, "rmtree", interrupted)
    assert not (store.blobs / lost_digest).exists()
    assert staged.parent.is_dir()
    monkeypatch.setattr(storage.shutil, "rmtree", cleanup)
    recover_publications(store)
    recover_publications(store)
    assert not staged.parent.exists()
    assert shared.read_bytes() == original
    assert (store.blobs / historic_digest).read_bytes() == historic
