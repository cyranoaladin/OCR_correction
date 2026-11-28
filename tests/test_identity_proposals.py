import io

import pytest
from reportlab.pdfgen.canvas import Canvas

from atelier.copies import CopyPatch, patch_copy
from atelier.store import dump, one
from test_assembly import live
from test_assisted_workflow import assigned_copy
from test_receipts import browser, signed_copy


def identity_copy(tmp_path):
    raw = io.BytesIO()
    pdf = Canvas(raw, pagesize=(560, 720))
    pdf.setFont("Helvetica", 20)
    for y, text in ((666, "Camille FICTIF - 001"), (620, "Alex BIBLIO - 002"),
                    (580, "TEXTE NON DECLARE - 7"), (285, "DUPONT Jules - 103")):
        pdf.drawString(50, y, text)
    pdf.showPage()
    pdf.drawString(50, 650, "Autre page fictive.")
    pdf.showPage()
    pdf.save()
    store, copy_id, page = assigned_copy(tmp_path, raw.getvalue())
    with store.transaction(write=True) as conn:
        assessment = one(conn, "SELECT assessment_id FROM submission WHERE id=?", (copy_id,))["assessment_id"]
        for code, last, first in (("002", "Biblio", "Alex"), ("103", "Dupont", "Jules"), ("7", "Octet", "Court")):
            student = one(conn, """INSERT INTO student(workspace_id,student_id,nom,prenom)
                VALUES (1,?,?,?) RETURNING id,student_id,nom,prenom""", (code, last, first))
            conn.execute("INSERT INTO roster(assessment_id,student_id,identity) VALUES (?,?,?)",
                         (assessment, student["id"], dump(student)))
        foreign_page = one(conn, "SELECT id FROM source_page WHERE id<>?", (page,))["id"]
    return store, copy_id, page, foreign_page


def route(copy_id, page):
    return f"/api/v1/copies/{copy_id}/pages/{page}/identity-proposals"


def test_header_suggestions_mask_known_identities_without_exposing_ocr(tmp_path):
    store, copy_id, page, _ = identity_copy(tmp_path)
    signed = signed_copy(store, copy_id, page)
    manual = [0.7, 0.75, 0.13, 0.12]
    with browser(store) as client:
        current_version = live(client, copy_id)["copy"]["version"]
        before = client.patch(f"/api/v1/copies/{copy_id}", json={"version": current_version,
            "masks": [{"page_id": page, "approved": True, "boxes": [manual]}]}).json()["copy"]
        result = client.post(route(copy_id, page), json={"version": before["version"]})
        assert result.status_code == 200, result.text
        preview = result.json()
        assert preview["candidate_ids"] == [1, 2] and preview["multiple"] is True and preview["added_masks"] == 2
        assert "TEXTE NON DECLARE" not in result.text and "Camille" not in result.text
        body = live(client, copy_id)
        after = body["copy"]
        mask, = after["masks"]
        assert mask["boxes"][0] == manual and len(mask["boxes"]) == 3 and not mask["approved"]
        assert after["student_id"] == before["student_id"] and after["regions"] == before["regions"]
        assert after["final_id"] == signed["id"]
        export = client.get(f"/api/v1/assessments/{after['assessment_id']}/export", params={"format": "json"})
        assert export.status_code == 200 and export.json()["snapshots"] == [signed]
        assert "candidate_ids" not in export.text and "Biblio" not in export.text and "TEXTE NON DECLARE" not in export.text
        assert client.get(f"/api/v1/copies/{copy_id}/masked/{page}").headers["content-type"] == "image/jpeg"
        preview_send = client.post(f"/api/v1/copies/{copy_id}/jobs/preview", json={
            "version": after["version"], "kind": "read", "provider": "chatgpt", "model": "fictif", "estimate": "0",
        })
        assert preview_send.status_code == 409 and "masquage" in preview_send.text
        again = client.post(route(copy_id, page), json={"version": after["version"]})
        assert again.status_code == 200 and again.json()["added_masks"] == 0
        assert live(client, copy_id)["copy"]["version"] == after["version"]
    with browser(store) as without_session:
        assert without_session.get(f"/api/v1/copies/{copy_id}/masked/{page}").status_code == 403
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0
        assert not conn.execute("SELECT 1 FROM audit WHERE data LIKE '%TEXTE NON DECLARE%'").fetchone()
        assert not conn.execute("SELECT 1 FROM copy_revision WHERE data LIKE '%TEXTE NON DECLARE%'").fetchone()


@pytest.mark.parametrize("changed", ["copy", "source", "roster"])
def test_inflight_identity_detection_requires_current_copy_source_and_roster(tmp_path, monkeypatch, changed):
    from atelier import identity_routes

    store, copy_id, page, foreign_page = identity_copy(tmp_path)
    retained = [0.6, 0.5, 0.15, 0.1]

    def concurrent_change(*_):
        with store.transaction(write=True) as conn:
            if changed == "copy":
                patch_copy(conn, copy_id, CopyPatch(version=1, masks=[{"page_id": page, "boxes": [retained]}]))
            elif changed == "source":
                conn.execute("UPDATE source_page SET digest=(SELECT digest FROM source_page WHERE id=?) WHERE id=?",
                             (foreign_page, page))
            else:
                conn.execute("UPDATE roster SET identity=json_set(identity,'$.nom','Autre') WHERE student_id=2")
        return [{"text": "FICTIF Camille - 001", "box": [.1, .1, .32, .06]}]

    monkeypatch.setattr(identity_routes, "read_page", concurrent_change)
    with browser(store) as client:
        assert client.post(route(copy_id, foreign_page), json={"version": 1}).status_code == 404
        result = client.post(route(copy_id, page), json={"version": 1})
        assert result.status_code == 409 and "candidate_ids" not in result.text
        masks = live(client, copy_id)["copy"]["masks"]
        assert masks == ([{"page_id": page, "approved": False, "boxes": [retained]}] if changed == "copy" else [])


def test_detected_box_on_rotated_view_is_returned_in_canonical_coordinates():
    from atelier.identity_routes import proposals

    roster = [{"student_id": 4, "identity": dump({"student_id": "004", "nom": "Fictif", "prenom": "Camille"})}]
    detected, = proposals([{"text": "Camille Fictif", "box": [.15, .1, .4, .05]}], roster, 90)
    assert detected["candidate_ids"] == [4]
    assert detected["box"] == pytest.approx([.1, .45, .05, .4])
