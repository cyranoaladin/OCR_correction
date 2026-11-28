import pytest

from atelier.assistance import plan
from atelier.documents import prepare_upload
from atelier.store import load
from atelier.worker import apply_reference_import

from test_audit_pedagogie import copy_from_image, patch_copy, post_json, printed
from test_receipts import browser


def setup_references(tmp_path):
    rubric = [{"id": f"C{index}", "question": f"Q{index}", "label": f"Calcul {index}", "max": "1"}
              for index in range(1, 4)]
    store, copy_id, page_id = copy_from_image(
        tmp_path, printed("x = 1"), subject="Ancien sujet complet", reference="Ancien corrigé complet", rubric=rubric)
    with store.transaction(write=True) as conn:
        assessment_id = conn.execute("SELECT assessment_id FROM submission WHERE id=?", (copy_id,)).fetchone()[0]
        file = prepare_upload("figure.png", printed("Figure Q1"), store.blobs, extract_text=True)
        figure_id = apply_reference_import(conn, assessment_id, file, "subject")["page_ids"][0]
    return store, assessment_id, copy_id, page_id, figure_id


def save_payload(state, question_references):
    ass = state["assessment"]
    return {"version": ass["version"], "subject": ass["subject"], "reference": ass["reference"],
            "rounding": ass["rounding"], "rubric": ass["rubric"], "question_references": question_references}


def test_versioned_question_references_scope_context_and_stale_only_linked_decisions(tmp_path):
    store, assessment_id, copy_id, page_id, figure_id = setup_references(tmp_path)
    copy_path, assessment_path = f"/api/v1/copies/{copy_id}", f"/api/v1/assessments/{assessment_id}"
    with browser(store) as client:
        draft = client.get(copy_path).json()
        regions = [{"id": f"R{index}", "question": f"Q{index}", "page_id": page_id, "validated": True,
                    "box": [.1, index*.12, .6, .1], "text": f"x = {index}"} for index in range(1, 4)]
        copy = patch_copy(client, copy_path, {"version": draft["copy"]["version"],
                          "masks": [{"page_id": page_id, "approved": True}], "regions": regions})
        with store.transaction() as conn:
            old_grade = plan(store, conn, copy_id, source={"kind": "grade", "question": "Q1"})
            initial_ocr = plan(store, conn, copy_id, source={"kind": "read"})["payload"]
        assert old_grade["payload"]["subject"] == "Ancien sujet complet"
        assert "question_references" not in old_grade["payload"]

        sources = {"Q1": {"exercise": "EX-1", "statement": "Trouver le premier repère.",
                          "instructions": "Justifier.", "reference": "Premier total.",
                          "variants": "Accepter l’écriture par fraction.", "figure_ids": [figure_id]},
                   "Q2": {"exercise": "EX-1", "statement": "Reprendre le premier calcul.",
                          "reference": "Deuxième total.", "dependencies": ["Q1"]},
                   "Q3": {"exercise": "EX-2", "statement": "Calcul étranger.",
                          "reference": "Corrigé hors périmètre."}}
        state = client.get(assessment_path).json()
        response = client.put(assessment_path + "/rubric", json=save_payload(state, sources))
        assert response.status_code == 200, response.text
        saved = client.get(assessment_path).json()
        assert saved["assessment"]["question_references"]["Q1"]["figure_ids"] == [figure_id]
        assert response.json() == saved["assessment"]
        with store.transaction() as conn:
            ocr = plan(store, conn, copy_id, source={"kind": "read"})["payload"]
            grade = plan(store, conn, copy_id, source={"kind": "grade", "question": "Q2"})
        assert ocr == initial_ocr
        assert [row["question"] for row in grade["payload"]["question_references"]] == ["Q1", "Q2"]
        assert grade["payload"]["reference"] != "Ancien corrigé complet"
        assert [row["id"] for row in grade["payload"]["criteria"]] == ["C2"]
        assert [row["id"] for row in grade["payload"]["regions"]] == ["R1", "R2"]
        assert grade["images"] == [] and "figure_ids" not in grade["payload"]["question_references"][0]

        copy = client.get(copy_path).json()["copy"]
        for index in range(1, 4):
            copy = post_json(client, copy_path + "/decisions", {"version": copy["version"], "criterion_id": f"C{index}",
                             "region_id": f"R{index}", "points": "1", "motive": "Extrait vérifié."})["copy"]
        snapshot = post_json(client, copy_path + "/finalize", {"version": copy["version"]})
        assert snapshot["assessment"]["question_references"]["Q1"]["reference"] == "Premier total."
        changed = {**sources, "Q1": {**sources["Q1"], "reference": "Nouveau premier total."}}
        payload = save_payload(saved, changed)
        preview = post_json(client, assessment_path + "/rubric/impact", payload)
        assert preview["criteria"] == ["C1", "C2"]
        assert client.put(assessment_path + "/rubric", json=payload).status_code == 200
        after = client.get(copy_path).json()["copy"]
        assert after["final_id"] is None
        assert after["decisions"]["C1"]["status"] == after["decisions"]["C2"]["status"] == "a_revoir"
        assert after["decisions"]["C3"] == copy["decisions"]["C3"]
        with store.transaction() as conn:
            revision = conn.execute("SELECT data FROM assessment_revision WHERE assessment_id=? AND version=?",
                                    (assessment_id, snapshot["assessment"]["version"])).fetchone()
            assert load(revision[0])["question_references"]["Q1"]["reference"] == "Premier total."
        draft = client.get(assessment_path).json()
        unchanged = save_payload(draft, None)
        unchanged.pop("question_references")
        assert client.put(assessment_path + "/rubric", json=unchanged).json() == draft["assessment"]
        revised = [{**regions[0], "validated": False, "issue": "Lecture à revoir", "impact": 2}, *regions[1:]]
        reopened = patch_copy(client, copy_path, {"version": after["version"], "regions": revised})
        assert reopened["score"]["blocked"] == ["C1", "C2"]
        with store.transaction() as conn:
            assert plan(store, conn, copy_id, source={"kind": "grade", "question": "Q3"})["criterion_ids"] == ["C3"]


@pytest.mark.parametrize("wrong", ["scan", "unknown_question", "cycle", "mixed_cycle"])
def test_rejects_invalid_question_links_without_moving_version(tmp_path, wrong):
    store, assessment_id, _, scan_id, figure_id = setup_references(tmp_path)
    assessment_path = f"/api/v1/assessments/{assessment_id}"
    initial = {"Q1": {"exercise": "EX-1", "statement": "Lire la figure.", "figure_ids": [figure_id]}}
    if wrong == "scan":
        initial["Q1"]["figure_ids"] = [scan_id]
    elif wrong == "unknown_question":
        initial["Q1"]["dependencies"] = ["Q9"]
    elif wrong == "cycle":
        initial["Q2"] = {"exercise": "EX-2", "statement": "Comparaison.", "dependencies": ["Q1"]}
        initial["Q1"]["dependencies"] = ["Q2"]
    else:
        initial["Q1"]["dependencies"] = ["Q2"]
    with browser(store) as client:
        state = client.get(assessment_path).json()
        payload = save_payload(state, initial)
        if wrong == "mixed_cycle":
            payload["rubric"] = [item if item["id"] != "C2" else {**item, "dependencies": ["C1"]}
                                 for item in payload["rubric"]]
        response = client.put(assessment_path + "/rubric", json=payload)
        assert response.status_code == 422, response.text
        assert client.get(assessment_path).json()["assessment"] == state["assessment"]


def test_variant_and_makeup_session_survive_rubric_update(tmp_path):
    store, assessment_id, _, _, _ = setup_references(tmp_path)
    with browser(store) as client:
        source = client.get(f"/api/v1/assessments/{assessment_id}").json()["assessment"]
        created = post_json(client, "/api/v1/assessments", {
            "title": "Rattrapage fictif", "group_id": source["group_id"], "date": source["date"],
            "profile": source["profile"], "variant": "B", "session": "rattrapage",
        })
        path = f"/api/v1/assessments/{created['id']}"
        response = client.put(path + "/rubric", json={"version": created["version"], "rubric": source["rubric"]})
        assert response.status_code == 200, response.text
        saved = client.get(path).json()["assessment"]
        assert saved["variant"] == "B" and saved["session"] == "rattrapage"
        assert source["variant"] == "A" and "session" not in source
        listed = {item["id"]: item for item in client.get("/api/v1/state").json()["assessments"]}
        assert listed[created["id"]]["session"] == "rattrapage" and listed[created["id"]]["variant"] == "B"
