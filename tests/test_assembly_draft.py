import io

from fastapi import HTTPException
from reportlab.pdfgen.canvas import Canvas

from atelier import assembly
from atelier.documents import prepare_upload
from atelier.store import load
from atelier.worker import apply_import
from test_assembly import fixture, live
from test_receipts import browser


def imported_class(tmp_path):
    store, assessment, _, _, (_, absent) = fixture(tmp_path)
    buffer = io.BytesIO()
    pdf = Canvas(buffer, pagesize=(280, 380))
    for number in range(1, 7):
        pdf.setPageRotation(180 if number == 4 else 0)
        if number != 2:
            pdf.drawString(21, 200, f"Feuillet fictif distinct {number}.")
        pdf.showPage()
    pdf.save()
    files = prepare_upload("classe.pdf", buffer.getvalue(), store.blobs)
    with store.transaction(write=True) as conn:
        imported = apply_import(conn, assessment, files, "scan")
    return store, assessment, imported["file_ids"][0], imported["page_ids"], absent


def ids(groups):
    return [[page["page_id"] for page in group] for group in groups]


def version(draft):
    return {"draft_id": draft["draft_id"], "version": draft["version"]}


def test_split_draft_variable_lengths_roles_restart_and_atomic_confirmation(tmp_path):
    store, assessment, source, pages, absent = imported_class(tmp_path)
    path = f"/api/v1/assessments/{assessment}/assembly/draft"
    artifacts = set(store.blobs.iterdir())
    with browser(store) as client:
        proposal = client.post(path, json={"file_id": source, "method": "count", "pages_per_copy": 4})
        assert proposal.status_code == 200, proposal.text
        draft = proposal.json()
        assert ids(draft["groups"]) == [pages[:4], pages[4:]]
        before = client.get(f"/api/v1/assessments/{assessment}").json()
        assert len(before["copies"]) == 1
        assert all(not page["copy_id"] for page in before["pages"] if page["id"] in pages)
        a, b = draft["groups"]
        a[1]["role"] = "blank"
        a[-1]["role"] = "continuation"
        a[-1]["printed_number"] = 3
        b[-1]["role"] = "annex"
        updated = client.put(path, json={**version(draft), "groups": [a[:2], [a[3], a[2], b[1]], [b[0]]]})
        assert updated.status_code == 200, updated.text
        draft = updated.json()

    # The new app/client reads the same durable draft before doing any write.
    with browser(store) as client:
        resumed = client.get(path).json()
        assert resumed == draft
        assert ids(resumed["groups"]) == [pages[:2], [pages[3], pages[2], pages[5]], [pages[4]]]
        confirmed = client.post(path + "/confirm", json=version(resumed))
        assert confirmed.status_code == 200, confirmed.text
        created = confirmed.json()["copies"]
        assert [copy["page_ids"] for copy in created] == ids(draft["groups"])
        assert all(not copy["complete"] and copy["student_id"] is None and copy["attendance"] == "present"
                   and not copy["pagination_gaps"] and copy["score"]["grade"] is None for copy in created)
        saved_pages = [entry for copy in created for entry in live(client, copy["id"])["pages"]]
        assert [entry["role"] for entry in saved_pages] == ["answer", "blank", "continuation", "answer", "annex", "answer"]
        assert all(entry["file_id"] == source for entry in saved_pages)
        assert next(entry for entry in saved_pages if entry["id"] == pages[3])["source_rotation"] == 180
        assert client.get(path).json() is None
        assert client.post(path + "/confirm", json=version(resumed)).status_code == 409
        roster = client.get(f"/api/v1/assessments/{assessment}").json()["roster"]
        assert next(item for item in roster if item["id"] == absent)["attendance"] == "absent"
        assert client.get(f"/api/v1/assessments/{assessment}/report").json()["count"] == 0
    assert set(store.blobs.iterdir()) == artifacts
    with store.transaction() as conn:
        record = load(conn.execute("SELECT data FROM audit WHERE kind='découpage assisté'").fetchone()[0])
        assert record["copies"] == 3 and record["pages"] == 6
        revisions = [load(row[0])["split"] for row in conn.execute(
            "SELECT data FROM audit WHERE kind='modification d’assemblage' AND json_type(data,'$.split')='object' ORDER BY entity"
        )]
        assert all(item["file_id"] == source and len(item["source_sha256"]) == 64 and item["draft_id"] == record["draft_id"]
                   for item in revisions)
        assert ids(item["pages"] for item in revisions) == ids(draft["groups"])
        assert [[page["initial_group"] for page in item["pages"]] for item in revisions] == [[1, 1], [1, 1, 2], [2]]


def test_separators_preserve_pages_and_cancel_never_applies_draft(tmp_path):
    store, assessment, source, pages, _ = imported_class(tmp_path)
    path = f"/api/v1/assessments/{assessment}/assembly/draft"
    payload = {"file_id": source, "method": "separators", "separators_after": [pages[4], pages[1]]}
    with browser(store) as client:
        assert client.post(path, json={**payload, "separators_after": [pages[-1]]}).status_code == 422
        proposal = client.post(path, json=payload)
        assert proposal.status_code == 200, proposal.text
        draft = proposal.json()
        assert ids(draft["groups"]) == [pages[:2], pages[2:5], pages[5:]]
        assert [page for group in ids(draft["groups"]) for page in group] == pages
        for invalid in ([draft["groups"][0], draft["groups"][2]], [*draft["groups"], draft["groups"][0]]):
            assert client.put(path, json={**version(draft), "groups": invalid}).status_code == 422
        assert client.get(path).json() == draft
        assert client.request("DELETE", path, json=version(draft)).status_code == 200
        assert client.get(path).json() is None
        view = client.get(f"/api/v1/assessments/{assessment}").json()
        assert len(view["copies"]) == 1
        assert all(not page["copy_id"] for page in view["pages"] if page["id"] in pages)


def test_concurrent_draft_changes_and_source_assignment_are_refused(tmp_path):
    store, assessment, source, pages, _ = imported_class(tmp_path)
    path = f"/api/v1/assessments/{assessment}/assembly/draft"
    payload = {"file_id": source, "method": "count", "pages_per_copy": 2}
    with browser(store) as first, browser(store) as second:
        draft = first.post(path, json=payload).json()
        assert second.post(path, json=payload).status_code == 409
        modified = first.put(path, json={**version(draft), "groups": list(reversed(draft["groups"]))}).json()
        assert second.put(path, json={**version(draft), "groups": draft["groups"]}).status_code == 409
        assert second.post(path + "/confirm", json=version(draft)).status_code == 409
        assert first.request("DELETE", path, json=version(modified)).status_code == 200
        renewed = second.post(path, json=payload).json()
        assert first.post(path + "/confirm", json=version(draft)).status_code == 409
        claim = first.post(f"/api/v1/assessments/{assessment}/copies", json={"page_ids": [pages[0]]})
        assert claim.status_code == 200, claim.text
        assert second.get(path).json()["stale"] is True
        assert second.post(path + "/confirm", json=version(renewed)).status_code == 409
        view = second.get(f"/api/v1/assessments/{assessment}").json()
        assert len(view["copies"]) == 2
        assert second.request("DELETE", path, json=version(renewed)).status_code == 200


def test_confirmation_rolls_back_all_groups_and_keeps_draft_on_failure(tmp_path, monkeypatch):
    store, assessment, source, pages, _ = imported_class(tmp_path)
    path = f"/api/v1/assessments/{assessment}/assembly/draft"
    save_pages = assembly.insert_placements
    calls = []

    def refuse_second_group(conn, copy_id, new_pages):
        if new_pages:
            calls.append(copy_id)
            if len(calls) == 2:
                raise HTTPException(409, "Échec fictif en cours de confirmation.")
        save_pages(conn, copy_id, new_pages)

    with browser(store) as client:
        draft = client.post(path, json={"file_id": source, "method": "count", "pages_per_copy": 2}).json()
        monkeypatch.setattr(assembly, "insert_placements", refuse_second_group)
        assert client.post(path + "/confirm", json=version(draft)).status_code == 409
        assert len(calls) == 2
        assert client.get(path).json() == draft
        view = client.get(f"/api/v1/assessments/{assessment}").json()
        assert len(view["copies"]) == 1
        assert all(not page["copy_id"] for page in view["pages"] if page["id"] in pages)
        with store.transaction() as conn:
            assert not conn.execute("SELECT 1 FROM audit WHERE kind='découpage assisté'").fetchone()
