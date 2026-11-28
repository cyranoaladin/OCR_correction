import importlib
import io
import zipfile

from fastapi.testclient import TestClient
import pytest
from reportlab.pdfgen.canvas import Canvas

from atelier.assessment_routes import AssessmentInput, create_assessment, update_rubric
from atelier.copies import CopyInput, CopyPatch, create_copy, finalize, patch_copy, record_decision
from atelier.documents import prepare_upload
from atelier.grading import DecisionInput, RubricInput
from atelier.school import CsvInput, import_csv
from atelier.store import Store, one
from atelier.worker import apply_import


@pytest.fixture
def privacy_module():
    return importlib.import_module("atelier.privacy")


def scans(*lines):
    stream = io.BytesIO()
    book = Canvas(stream, invariant=1)
    for text in lines:
        book.drawString(60, 735, text)
        book.showPage()
    book.save()
    return stream.getvalue()


def archive(**entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as packed:
        for name, data in entries.items():
            packed.writestr(name + ".pdf", data)
    return stream.getvalue()


def make_class(store):
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n001;Fictif-Un;A;1A\n002;Fictif-Deux;B;1A",
                                year="2026-2027"))
        group = one(conn, "SELECT id FROM school_group")["id"]
        assessment = create_assessment(conn, AssessmentInput(title="Cas de confidentialité",
            date="2000-11-21", profile="Première EDS mathématiques", group_id=group))["id"]
        update_rubric(conn, assessment, RubricInput(version=1, rubric=[
            {"id": "C1", "question": "Q1", "label": "Lecture", "max": "2"}
        ]))
        ids = [row[0] for row in conn.execute("SELECT id FROM student ORDER BY student_id")]
    return assessment, *ids


def final_copy(conn, assessment, student, page_id, token):
    copy = create_copy(conn, assessment, CopyInput(student_id=student, page_ids=[page_id], complete=True))
    data = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], regions=[
        {"id": "R1", "page_id": page_id, "box": [0, 0, 1, 1], "question": "Q1",
         "text": token, "validated": True}
    ], annotations=[{"id": "A1", "region_id": "R1", "text": "Preuve notée"}]))["copy"]
    data = record_decision(conn, copy["id"], DecisionInput(version=data["version"], criterion_id="C1",
             points="2", region_id="R1", motive="Preuve présentée"))["copy"]
    snapshot = finalize(conn, data["id"], data["version"])
    return snapshot


@pytest.fixture
def classroom(tmp_path):
    store = Store(tmp_path / "store")
    store.init()
    assessment, left, right = make_class(store)
    files = prepare_upload("fichier-à-identités.pdf", scans("Marqueur A", "Marqueur B"), store.blobs)
    with store.transaction(write=True) as conn:
        page_a, page_b = apply_import(conn, assessment, files, "scan")["page_ids"]
        copy_a = final_copy(conn, assessment, left, page_a, "TRACE_A")
        copy_b = final_copy(conn, assessment, right, page_b, "TRACE_B")
    return store, assessment, left, right, copy_a, copy_b


def test_export_is_individual_and_preserves_readings_decisions_and_snapshot(privacy_module, classroom):
    store, _, student, _, left, _ = classroom
    with store.transaction() as conn:
        export = privacy_module.student_export(conn, student)
    assert export["schema_version"] == "1.0"
    assert export["student"]["student_id"] == "001"
    assert export["enrollments"][0]["name"] == "1A"
    assert export["roster"][0]["attendance"] == "present"
    assert len(export["copies"]) == 1
    record = export["copies"][0]
    assert record["copy"]["regions"][0]["text"] == "TRACE_A"
    assert record["copy"]["decisions"]["C1"]["points"] == "2"
    assert record["copy"]["annotations"][0]["text"] == "Preuve notée"
    assert record["snapshots"][0]["id"] == left["id"]
    assert record["snapshots"][0]["score"]["grade"] == "20.00"
    assert len(record["history"]) >= 3
    assert "TRACE_B" not in str(export) and "Fictif-Deux" not in str(export)
    assert "fichier-à-identités.pdf" not in str(export)
    assert {"source", "page_jpeg", "thumbnail_jpeg"} <= {item["kind"] for item in export["cas"]}


def test_shared_pdf_prevents_targeted_purge(privacy_module, classroom):
    store, _, student, _, _, _ = classroom
    with store.transaction() as conn:
        impact = privacy_module.purge_impact(conn, student)
    assert impact["status"] == "bloqué"
    assert impact["deletion_available"] is False
    assert "shared_source" in {entry["code"] for entry in impact["blockers"]}
    assert impact["counts"]["copies"] == 1
    assert impact["counts"]["snapshots"] == 1
    assert "Fictif-Deux" not in str(impact)
    assert {"files", "exports", "backups"} <= set(impact["manual_scope"])


def test_shared_zip_blocks_even_if_each_child_file_is_exclusive(privacy_module, tmp_path):
    store = Store(tmp_path / "archived")
    store.init()
    assessment, left, right = make_class(store)
    files = prepare_upload("lot-fictif.zip", archive(a=scans("A"), b=scans("B")), store.blobs)
    with store.transaction(write=True) as conn:
        page_a, page_b = apply_import(conn, assessment, files, "scan")["page_ids"]
        create_copy(conn, assessment, CopyInput(student_id=left, page_ids=[page_a]))
        create_copy(conn, assessment, CopyInput(student_id=right, page_ids=[page_b]))
    with store.transaction() as conn:
        impact = privacy_module.purge_impact(conn, left)
    codes = {entry["code"] for entry in impact["blockers"]}
    assert "shared_container" in codes and "shared_source" not in codes


def test_exclusive_copy_is_analyzable_and_preview_never_deletes_anything(privacy_module, tmp_path):
    store = Store(tmp_path / "exclusive")
    store.init()
    assessment, student, _ = make_class(store)
    upload = prepare_upload("page.pdf", scans("Copie exclusive"), store.blobs)
    with store.transaction(write=True) as conn:
        page = apply_import(conn, assessment, upload, "scan")["page_ids"][0]
        create_copy(conn, assessment, CopyInput(student_id=student, page_ids=[page]))
    with store.transaction() as conn:
        impact = privacy_module.purge_impact(conn, student)
        assert privacy_module.purge_impact(conn, student) == impact
        assert privacy_module.student_export(conn, student)["copies"]
    assert impact["status"] == "aperçu" and impact["blockers"] == []
    assert impact["deletion_available"] and impact["preview_token"]
    assert (store.blobs / upload[0]["digest"]).is_file()


def test_historical_misattribution_never_exports_manuscript_of_current_other_student(privacy_module, tmp_path):
    store = Store(tmp_path / "reassignment")
    store.init()
    assessment, left, right = make_class(store)
    files = prepare_upload("attribution.pdf", scans("Page unique"), store.blobs)
    with store.transaction(write=True) as conn:
        page = apply_import(conn, assessment, files, "scan")["page_ids"][0]
        historical = final_copy(conn, assessment, left, page, "TRACE_REATTRIBUEE")
        copy_id = historical["copy"]["id"]
        version = one(conn, "SELECT version FROM submission WHERE id=?", (copy_id,))["version"]
        patch_copy(conn, copy_id, CopyPatch(version=version, student_id=right))
    with store.transaction() as conn:
        old = privacy_module.student_export(conn, left)
        new = privacy_module.student_export(conn, right)
        impact = privacy_module.purge_impact(conn, left)
    assert old["copies"] == [] and old["cas"] == []
    assert old["historical_associations"][0]["copy_id"] == copy_id
    assert "TRACE_REATTRIBUEE" not in str(old)
    assert new["copies"][0]["copy"]["regions"][0]["text"] == "TRACE_REATTRIBUEE"
    assert new["copies"][0]["snapshots"] == []
    assert "Fictif-Un" not in str(new)
    assert "reassigned_copy" in {entry["code"] for entry in impact["blockers"]}


def test_endpoints_export_download_and_settings_version(classroom):
    from atelier.api import create_app
    store, _, student, _, _, _ = classroom
    app = create_app(store.root)
    client = TestClient(app, base_url="http://127.0.0.1:8765", headers={"X-Atelier": "1"})
    settings = client.get("/api/v1/privacy/settings").json()
    assert settings["retention"]["active_days"] is None
    configured = {**settings, "establishment": "Lycée fictif", "jurisdiction": "France",
                  "retention": {"active_days": 10, "exports_days": 30, "backups_days": 40}}
    result = client.put("/api/v1/privacy/settings", json=configured)
    assert result.status_code == 200, result.text
    assert result.json()["version"] == settings["version"] + 1
    assert client.put("/api/v1/privacy/settings", json=configured).status_code == 409
    assert client.get("/api/v1/privacy/settings").json()["establishment"] == "Lycée fictif"
    assert client.put("/api/v1/privacy/settings", json=configured, headers={"Origin": "https://tiers.invalid"}).status_code == 403
    notice = client.get("/api/v1/privacy/notice")
    assert notice.status_code == 200 and "attachment" in notice.headers["content-disposition"]
    assert "Lycée fictif" in notice.text and "10 jours" in notice.text
    assert "Fictif-Un" not in notice.text
    path = f"/api/v1/students/{student}/privacy"
    download = client.get(path + "/export")
    assert download.status_code == 200 and "attachment" in download.headers["content-disposition"]
    assert download.headers["cache-control"] == "no-store"
    assert download.json()["student"]["student_id"] == "001"
    assert client.get(path + "/impact").json()["retention"]["active_due_count"] == 1
    assert client.get(path + "/export", headers={"Origin": "https://tiers.invalid"}).status_code == 403
    assert client.get(path + "/export", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/v1/students/999999/privacy/export").status_code == 404
