import io
import os
import subprocess
import sys
import time
from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

from atelier.assessment_routes import AssessmentInput, create_assessment
from atelier.documents import store_blob
from atelier.jobs import enqueue
from atelier.school import group
from atelier.store import Store, one


def wait_until(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := predicate():
            return result
        time.sleep(.05)
    raise AssertionError("La tâche n’a pas atteint l’état attendu dans le délai.")


def stop(worker):
    if worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=8)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()


def test_real_worker_sigkill_and_restart_preserve_import_exactly_once(tmp_path):
    store = Store(tmp_path)
    store.init()
    stream = io.BytesIO()
    document = Canvas(stream)
    for page in range(36):
        document.drawString(56, 720, f"Preuve fictive de reprise, page {page + 1}.")
        document.showPage()
    document.save()
    digest = store_blob(store.blobs, stream.getvalue())
    with store.transaction(write=True) as conn:
        classroom = group(conn, 1, "2026-2027", "Groupe fictif")
        assessment = create_assessment(conn, AssessmentInput(group_id=classroom["id"], title="Reprise fictive",
                                       date="2026-11-21", profile="Première EDS mathématiques"))
        job = enqueue(conn, "import", assessment["id"],
                      {"digest": digest, "name": "reprise.pdf", "document_kind": "scan"})

    def job_state():
        with store.transaction() as conn:
            return one(conn, "SELECT state,attempt FROM job WHERE id=?", (job["id"],))

    env = {**os.environ, "ATELIER_DATA": str(tmp_path), "ATELIER_PDF_DPI": "145",
           "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    adjacent = store.blobs / ".publication-import-9-aaaaaaaa"
    adjacent.mkdir()
    unrelated = adjacent / "a-conserver.txt"
    unrelated.write_text("Fichier fictif voisin.")
    symlink = store.blobs / ".publication-import-9-deadbeef"
    symlink.symlink_to(adjacent, target_is_directory=True)
    worker = subprocess.Popen([sys.executable, "-m", "atelier.worker"], env=env)
    try:
        wait_until(lambda: job_state()["state"] == "running", 12)
        staging = wait_until(lambda: next((path for path in store.blobs.glob(".publication-import-*")
                                           if path not in {adjacent, symlink}), None), 5)
        wait_until(lambda: next(staging.glob("data/atelier-preparation-*/input/source"), None), 5)
        worker.kill()
        assert worker.wait(timeout=3) < 0
        assert staging.is_dir()
    finally:
        stop(worker)
    another = subprocess.Popen([sys.executable, "-m", "atelier.worker"], env=env)
    try:
        wait_until(lambda: job_state()["state"] == "succeeded", 50)
        assert job_state()["attempt"] == 2
        assert not staging.exists()
        assert symlink.is_symlink()
        assert unrelated.read_text() == "Fichier fictif voisin."
        with store.transaction() as conn:
            assert one(conn, "SELECT count(*) n FROM source_file")["n"] == 1
            assert one(conn, "SELECT count(*) n FROM source_page")["n"] == 36
    finally:
        stop(another)
