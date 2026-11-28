from atelier.copies import CopyPatch, patch_copy, record_decision
from atelier.grading import DecisionInput

from test_assisted_workflow import assigned_copy
from test_receipts import browser


def test_remediation_requires_teacher_review_and_a_retained_difficulty(tmp_path):
    store, copy_id, page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        state = patch_copy(conn, copy_id, CopyPatch(version=1, regions=[{"id": "R1", "page_id": page,
                           "box": [0, 0, 1, 1], "text": "x = 2", "question": "Q1", "validated": True}]))["copy"]
        reviewed = record_decision(conn, copy_id, DecisionInput(version=state["version"], criterion_id="C1",
                                   points="1", region_id="R1", motive="La solution négative manque."))["copy"]
    bank = f"/api/v1/assessments/{reviewed['assessment_id']}/remediation"
    suggestions = f"/api/v1/copies/{copy_id}/remediation"
    common = {"criterion_id": "C1", "title": "Vérifier les deux racines", "instructions": "Résoudre x² = 9 dans ℝ.",
              "solution": "−3 et 3.", "validated": True}
    with browser(store) as client:
        input_bank = {"version": 1, "activities": [{"id": f"A{i}", **common, "validated": i != 0} for i in range(5)]}
        response = client.put(bank, json=input_bank)
        assert response.status_code == 200, response.text
        assert client.put(bank, json=input_bank).status_code == 409
        proposed = client.get(suggestions).json()["activities"]
        assert [row["id"] for row in proposed] == ["A1", "A2", "A3"]
        assert all(row["solution"] for row in proposed)
        result = client.get(f"/api/v1/copies/{copy_id}").json()["copy"]
        assert result["feedback"] == ""
