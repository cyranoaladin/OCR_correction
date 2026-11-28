from atelier.assessment_routes import update_rubric
from atelier.copies import CopyPatch, current, finalize, patch_copy, record_decision
from atelier.grading import DecisionInput, RubricInput
from atelier.jobs import enqueue
from test_assisted_workflow import assigned_copy
from test_receipts import browser


def scored_copy(tmp_path):
    store, identifier, page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        data = current(conn, identifier)
        assessment = data["assessment"]
        update_rubric(conn, assessment["id"], RubricInput(version=assessment["version"], rubric=[
            {"id": "A", "question": "Q1", "label": "Preuve", "max": "1"},
            {"id": "B", "question": "Q2", "label": "Suite", "max": "1", "dependencies": ["A"]},
            {"id": "C", "question": "Q3", "label": "Preuve", "max": "1"},
        ]))
        copy = patch_copy(conn, identifier, CopyPatch(version=current(conn, identifier)["copy"]["version"], regions=[
            {"id": key, "page_id": page, "question": question, "kind": kind, "text": literal,
             "box": [.1, y, .6, .12], "validated": True}
            for key, question, kind, literal, y in [
                ("R1", "Q1", "code", "print(10)", .1),
                ("R2", "Q2", "formula", "x²=4", .3),
                ("R3", "Q3", "text", "Le second cas est satisfait.", .5),
            ]
        ]))["copy"]
        for key, region in zip("ABC", copy["regions"]):
            copy = record_decision(conn, identifier, DecisionInput(
                version=copy["version"], criterion_id=key, points="1", region_id=region["id"],
                motive="La preuve répond au critère."))["copy"]
        copy = patch_copy(conn, identifier, CopyPatch(version=copy["version"], annotations=[
            {"id": "L1", "region_id": "R1", "criterion_id": "A", "text": "Vérifie la ligne."},
            {"id": "L3", "region_id": "R3", "criterion_id": "C", "text": "Second cas observé."},
        ], feedback="Vérifie la première ligne."))["copy"]
        snapshot = finalize(conn, identifier, copy["version"])
        copy = current(conn, identifier)["copy"]
        job = enqueue(conn, "python_check", identifier, {
            "region_id": "R1", "code": "print(10)", "copy_version": copy["version"],
            "cases": [{"input": "", "expected": "10\n"}],
        })
    return store, identifier, copy, job["id"], snapshot["id"]


def test_impact_is_read_only_and_confirmation_applies_actual_dependencies(tmp_path):
    store, identifier, copy, job, snapshot = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    change = {"version": copy["version"], "regions": [
        {**copy["regions"][0], "text": "print(100)", "validated": False}, *copy["regions"][1:],
    ]}
    with browser(store) as client:
        before = client.get(path).json()
        tasks = client.get(f"/api/v1/jobs/{job}").json()
        preview = client.post(path + "/retouches/impact", json=change)
        assert preview.status_code == 200, preview.text
        impact = preview.json()
        assert impact["criteria"] == ["A", "B"]
        assert impact["decisions_retained"] == ["C"]
        assert impact["annotations_to_review"] == ["L1"]
        assert impact["obsolete_snapshot"] == snapshot
        assert impact["report_changed"] and impact["feedback_to_review"]
        assert [(item["id"], item["kind"]) for item in impact["jobs"]] == [(job, "python_check")]
        assert client.get(path).json() == before
        assert client.get(f"/api/v1/jobs/{job}").json() == tasks
        no_reason = client.post(path + "/retouches/confirmer",
                                json={**change, "reason": " ", "impact_token": impact["token"]})
        assert no_reason.status_code == 422 and client.get(path).json() == before
        result = client.post(path + "/retouches/confirmer", json={**change, "reason": "Contrôle sur le scan.", "impact_token": impact["token"]})
        assert result.status_code == 200, result.text
        assert result.json()["history"][0]["reason"] == "Contrôle sur le scan."
        patched = result.json()["copy"]
        assert patched["decisions"]["A"]["status"] == patched["decisions"]["B"]["status"] == "a_revoir"
        assert patched["decisions"]["C"] == copy["decisions"]["C"]
        assert patched["final_id"] is None
        assert patched["annotations"][0]["needs_review"]
        assert not patched["annotations"][1].get("needs_review")


def test_presentation_and_stale_job_boundary(tmp_path):
    from atelier.jobs import control

    store, identifier, copy, job, snapshot = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    visual = {"version": copy["version"], "regions": [
        copy["regions"][0], {**copy["regions"][1], "presentation": "x=500", "presentation_disputed": True},
        copy["regions"][2],
    ]}
    with browser(store) as client:
        pre = client.post(path + "/retouches/impact", json=visual).json()
        assert not pre["criteria"] and not pre["jobs"] and pre["obsolete_snapshot"] is None
        result = client.post(path + "/retouches/confirmer", json={**visual, "reason": "Contrôle sur le scan.", "impact_token": pre["token"]})
        assert result.status_code == 200 and result.json()["copy"]["final_id"] == snapshot
        live = result.json()["copy"]
        changed = {"version": live["version"], "regions": [
            {**live["regions"][0], "validated": False}, *live["regions"][1:],
        ]}
        preview = client.post(path + "/retouches/impact", json=changed).json()
        with store.transaction(write=True) as conn:
            control(conn, job, "pause")
        stale = client.post(path + "/retouches/confirmer", json={**changed, "reason": "Contrôle sur le scan.", "impact_token": preview["token"]})
        assert stale.status_code == 409
        assert client.get(path).json()["copy"]["version"] == live["version"]


def test_annotation_criterion_must_match_question_and_detaches_after_reassignment(tmp_path):
    store, identifier, copy, _, _ = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    bad = [{**copy["annotations"][0], "criterion_id": "C"}, copy["annotations"][1]]
    with browser(store) as client:
        assert client.patch(path, json={"version": copy["version"], "annotations": bad}).status_code == 422
        changed = client.patch(path, json={"version": copy["version"], "regions": [
            {**copy["regions"][0], "question": "Q2"}, *copy["regions"][1:],
        ]}).json()["copy"]
        assert changed["annotations"][0]["criterion_id"] is None
        assert changed["annotations"][0]["text"] == copy["annotations"][0]["text"]
        assert changed["annotations"][0]["needs_review"]
        historical = client.get(f"{path}/history/{copy['version']}").json()["data"]
        assert historical["annotations"][0]["criterion_id"] == "A"
        assert changed["decisions"]["C"] == copy["decisions"]["C"]


def test_rescan_request_keeps_existing_snapshot_and_records_motive(tmp_path):
    store, identifier, copy, _, snapshot = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    page_id = copy["regions"][0]["page_id"]
    with browser(store) as client:
        before = client.get(f"/api/v1/pages/{page_id}/image").content
        response = client.post(f"{path}/pages/{page_id}/nouveau-scan",
                               json={"version": copy["version"], "reason": "Bas de page hors cadre."})
        assert response.status_code == 200, response.text
        reloaded = client.get(path).json()
        [request] = reloaded["copy"]["rescan_requests"]
        assert request["page_id"] == page_id and request["version"] == copy["version"] + 1
        assert request["reason"] == "Bas de page hors cadre." and request["author"] == "session_locale"
        assert request["status"] == "open" and request["date"]
        assert reloaded["copy"]["final_id"] == snapshot
        assert reloaded["copy"]["decisions"] == copy["decisions"]
        assert reloaded["history"][0]["kind"] == "demande d’un nouveau scan"
        assert client.get(f"/api/v1/pages/{page_id}/image").content == before


def test_presence_detects_copy_attribution_between_two_roster_edits(tmp_path):
    store, identifier, copy, _, _ = scored_copy(tmp_path)
    with browser(store) as client:
        assessment = f"/api/v1/assessments/{copy['assessment_id']}"
        initial = client.get(assessment).json()["roster"][0]
        path = f"{assessment}/roster/{initial['id']}"
        version = initial.get("condition_version", 1)
        changed = client.put(path, json={"version": version, "attendance": "retrieval_pending"})
        assert changed.status_code == 422
        first = client.put(path, json={"version": version, "attendance": "absent"})
        assert first.status_code == 200, first.text
        rejected = client.put(path, json={"version": version, "attendance": "exempt"})
        assert rejected.status_code == 409
        now = client.get(assessment).json()["roster"][0]
        assert now["attendance"] == "absent" and now["condition_version"] > version
        current_copy = client.get(f"/api/v1/copies/{identifier}").json()["copy"]
        assert current_copy["attendance"] == "absent"
        assert current_copy["decisions"] == copy["decisions"]


def test_reading_keeps_draft_checkbox_and_arrow_with_validated_literal(tmp_path):
    from atelier.assistance import plan

    store, identifier, copy, _, _ = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    original = copy["regions"][0]
    flagged = {**original, "draft": True, "checked_box": True, "arrow_to": "R2"}
    with browser(store) as client:
        bad = {"version": copy["version"], "regions": [{**flagged, "arrow_to": "foreign"}, *copy["regions"][1:]]}
        assert client.patch(path, json=bad).status_code == 422
        saved = client.patch(path, json={"version": copy["version"], "regions": [flagged, *copy["regions"][1:]]})
        assert saved.status_code == 200, saved.text
        saved_region = client.get(path).json()["copy"]["regions"][0]
        assert saved_region["text"] == original["text"]
        assert saved_region["draft"] and saved_region["checked_box"] and saved_region["arrow_to"] == "R2"
    with store.transaction() as conn:
        regions = plan(store, conn, identifier, source={"kind": "grade"})["payload"]["regions"]
        assert (regions[0]["draft"], regions[0]["checked_box"], regions[0]["arrow_to"]) == (True, True, "R2")


def test_rubric_revision_keeps_anchored_note_and_allows_subsequent_reading(tmp_path):
    store, identifier, copy, _, _ = scored_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        scoped = {**copy["regions"][0], "criterion_ids": ["A"]}
        region_edit = client.patch(path, json={"version": copy["version"], "regions": [scoped, *copy["regions"][1:]]})
        assert region_edit.status_code == 200, region_edit.text
        assessment = region_edit.json()["assessment"]
        rubric = [{**item, "question": "Q3"} if item["id"] == "A" else item for item in assessment["rubric"]]
        revision = client.put(f"/api/v1/assessments/{assessment['id']}/rubric",
                              json={"version": assessment["version"], "rubric": rubric})
        assert revision.status_code == 200, revision.text
        loaded = client.get(path).json()["copy"]
        found = loaded["annotations"][0]
        assert not found["criterion_id"] and found["needs_review"]
        assert found["text"] == copy["annotations"][0]["text"] and found["region_id"] == scoped["id"]
        assert loaded["annotations"][1] == copy["annotations"][1]
        new_reading = {**loaded["regions"][2], "text": "Autre lecture."}
        followup = client.patch(path, json={"version": loaded["version"], "regions": [*loaded["regions"][:2], new_reading]})
        assert followup.status_code == 200, followup.text
