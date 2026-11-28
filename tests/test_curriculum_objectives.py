from atelier.assistance import plan
from atelier.curriculum import catalog
from atelier.grading import Criterion
from atelier.school import PROFILES

from test_audit_pedagogie import copy_from_image, patch_copy, post_json, printed
from test_receipts import browser


def test_curriculum_metadata_and_objectives_are_scoped_by_catalogue_version():
    rows = catalog()
    assert {item["profile"] for item in rows} == set(PROFILES)
    assert len(rows) == 7
    for record in rows:
        assert record["discipline"] and record["level"]
        assert record["official_source"].startswith("https://") and record["retrieved"]
        ids = [item["id"] for item in record["objectives"]]
        assert ids and len(ids) == len(set(ids))
        assert all(key.startswith(record["id"] + ".") for key in ids)
    assert "objective_id" not in Criterion(id="Q1-C1", question="Q1", label="Lire", max="1").model_dump()


def test_objective_is_frozen_in_current_rubric_and_observation_without_changing_legacy_context(tmp_path):
    rubric = [{"id": "C1", "question": "Q1", "label": "Prouver une identité", "max": "1"},
              {"id": "C2", "question": "Q2", "label": "Lire une mesure", "max": "1"}]
    store, copy_id, page = copy_from_image(tmp_path, printed("Preuve fictive"), rubric=rubric)
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        initial = client.get(path).json()
        assessment = initial["assessment"]
        assert assessment["curriculum"]["id"] == "math-1-2026"
        endpoint = f"/api/v1/assessments/{assessment['id']}/rubric"
        payload = {"version": assessment["version"], "rubric": [
            {**rubric[0], "objective_id": "math-1-2026.raisonner"},
            {**rubric[1], "skill": "Objectif local libre"},
        ]}
        invalid = {**payload, "rubric": [{**rubric[0], "objective_id": "math-1-2019.raisonner"}, payload["rubric"][1]]}
        assert client.post(endpoint + "/impact", json=invalid).status_code == 422
        assert client.put(endpoint, json=invalid).status_code == 422
        assert client.get(path).json()["assessment"]["version"] == assessment["version"]
        saved = client.put(endpoint, json=payload)
        assert saved.status_code == 200, saved.text
        first, second = saved.json()["rubric"]
        assert first["objective_id"] == "math-1-2026.raisonner" and first["skill"] == "Raisonner"
        assert "objective_id" not in second and second["skill"] == "Objectif local libre"

        current = client.get(path).json()["copy"]
        regions = [{"id": f"R{index}", "page_id": page, "question": f"Q{index}",
                    "box": [.1,.2*index,.6,.1], "kind": "formula", "validated": True, "text": f"x = {index}"}
                   for index in (1, 2)]
        copy = patch_copy(client, path, {"version": current["version"], "regions": regions})
        with store.transaction() as conn:
            context = plan(store, conn, copy_id, source={"kind": "grade", "question": "Q1"})["payload"]
        assert context["criteria"][0]["skill"] == "Raisonner"
        assert "objective_id" not in context["criteria"][0]
        for index in (1, 2):
            copy = post_json(client, path + "/decisions", {
                "version": copy["version"], "criterion_id": f"C{index}", "points": "1",
                "region_id": f"R{index}", "motive": "Critère vérifié manuellement.",
            })["copy"]
        snapshot = post_json(client, path + "/finalize", {"version": copy["version"]})
        assert snapshot["assessment"]["rubric"][0]["objective_id"] == first["objective_id"]
    with browser(store) as reopened:
        assert reopened.get(path).json()["assessment"]["rubric"][0]["objective_id"] == first["objective_id"]
        observations = reopened.get(f"/api/v1/students/{initial['student']['id']}/history").json()["observations"]
        assert observations[0]["objective_id"] == first["objective_id"]
        assert observations[0]["skill"] == "Raisonner"
        assert "objective_id" not in observations[1] and observations[1]["skill"] == "Objectif local libre"
