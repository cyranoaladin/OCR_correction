import io
import os
import subprocess
import sys
import time
from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

from atelier.assessment_routes import AssessmentInput, create_assessment
from atelier.documents import prepare_upload
from atelier.school import group
from atelier.store import Store
from test_documents import archive, image_bytes
from test_receipts import browser
from test_recovery import stop, wait_until


def test_import_reports_prepared_pages_resumes_from_source_and_publishes_once(tmp_path):
    store = Store(tmp_path)
    store.init()
    count = 32
    buffer = io.BytesIO()
    pdf = Canvas(buffer)
    for page in range(count):
        pdf.drawString(40, 760, f"Page fictive de progression {page + 1}.")
        pdf.showPage()
    pdf.save()
    with store.transaction(write=True) as conn:
        classroom = group(conn, 1, "2026-2027", "Classe fictive")
        assessment = create_assessment(conn, AssessmentInput(group_id=classroom["id"], title="Progression",
                                       date="2026-11-22", profile="Première EDS mathématiques"))

    env = {key: value for key, value in os.environ.items()
           if key not in {"OPENAI_API_KEY", "OPENAI_PROJECT_ID", "OPENAI_ORGANIZATION"}}
    env.update(ATELIER_DATA=str(tmp_path), ATELIER_PDF_DPI="300",
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "backend"))
    with browser(store) as client:
        base = f"/api/v1/assessments/{assessment['id']}"
        upload = client.post(base + "/upload", files={"file": ("progression.pdf", buffer.getvalue(), "application/pdf")})
        assert upload.status_code == 202, upload.text
        path = f"/api/v1/jobs/{upload.json()['id']}"
        initial_files = set(store.blobs.iterdir())
        worker = subprocess.Popen([sys.executable, "-m", "atelier.worker"], env=env)
        try:
            def job_status():
                response = client.get(path)
                assert response.status_code == 200, response.text
                return response.json()

            def observing_progress():
                job = job_status()
                assert job["state"] in {"queued", "running"}, "L’import a fini sans exposer de progression intermédiaire."
                progress = (job.get("result") or {}).get("preparation")
                return progress if progress and 0 < progress["pages"] < count else None

            partial = wait_until(observing_progress, 16)
            assert partial["total"] == count
            assert not client.get(base).json()["pages"]
            pause = client.post(path + "/control", json={"action": "pause"})
            assert pause.status_code == 200 and pause.json()["state"] == "pausing"
            paused = wait_until(lambda: (job if (job := job_status())["state"] == "paused" else None), 8)
            assert paused["result"]["preparation"]["pages"] >= partial["pages"]
            assert set(store.blobs.iterdir()) == initial_files
            assert not client.get(base).json()["pages"]
            resumed = client.post(path + "/control", json={"action": "resume"})
            assert resumed.status_code == 200 and resumed.json()["state"] == "queued"
            assert resumed.json()["result"] is None
            final = wait_until(lambda: (job if (job := job_status())["state"] == "succeeded" else None), 35)
            assert final["attempt"] == 2
            assert len(final["result"]["page_ids"]) == len(client.get(base).json()["pages"]) == count
            assert [item["state"] for item in final["events"]] == ["queued", "running", "paused", "queued", "running", "succeeded"]
        finally:
            stop(worker)


def test_archive_progress_reports_count_without_promising_total(tmp_path):
    samples = []
    data = archive(("un.png", image_bytes()), ("deux.png", image_bytes("green")))
    records = prepare_upload("lot.zip", data, tmp_path, report_progress=samples.append)
    assert [len(record["pages"]) for record in records] == [1, 1]
    assert samples[-1] == {"pages": 2, "total": None}
    assert all(sample["total"] is None for sample in samples)
