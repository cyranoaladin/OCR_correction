import json

from atelier.assessment_routes import AssessmentInput, AssessmentRubricInput, create_assessment, update_rubric
from atelier.copies import CopyInput, create_copy, current
from atelier.documents import prepare_upload
from atelier.grading import RubricInput
from atelier.school import CsvInput, PROFILES, import_csv
from atelier.store import Store, one
from atelier.worker import apply_reference_import

from test_audit_pedagogie import copy_from_image, patch_copy, post_json, printed
from test_receipts import browser


def close_copy(client, copy_id, page, criteria, points, *, finalize=True):
    path = f"/api/v1/copies/{copy_id}"
    current = client.get(path).json()["copy"]
    regions = [{"id": f"R-{item['id']}", "page_id": page, "validated": True,
                "box": [.05, (index + 1)*.09, .75, .08], "question": item["question"],
                "criterion_ids": [item["id"]], "text": f"Ligne {index + 1}"}
               for index, item in enumerate(criteria)]
    current = patch_copy(client, path, {"version": current["version"], "regions": regions})
    for item, point in zip(criteria, points, strict=True):
        if point is None:
            continue
        current = post_json(client, path + "/decisions", {
            "version": current["version"], "criterion_id": item["id"], "points": point,
            "motive": "Étape observée sur la copie d’IDENTITE-FICTIVE." if point == "1" else "Justification à préciser.",
            "region_id": f"R-{item['id']}",
        })["copy"]
    return post_json(client, path + "/finalize", {"version": current["version"]}) if finalize else current


def test_complex_feedback_settings_keep_results_and_review(tmp_path):
    rubric = [{"id": f"C{i}", "question": f"Q{i}", "label": f"Justifier l’étape {i}", "max": "1"}
              for i in range(1, 7)]
    store, copy_id, page = copy_from_image(tmp_path, printed("Copie fictive"), rubric=rubric)
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        current = close_copy(client, copy_id, page, rubric, ["1", "1", "0.5", "0", None, None], finalize=False)
        broad = client.get(path + "/feedback/draft?length=standard&tone=vous&detail=preuves&density=detaillee").json()
        short = client.get(path + "/feedback/draft?length=court&tone=tu&detail=synthese&density=aucune").json()
        assert [item["id"] for item in broad["positive"]] == ["C1", "C2"]
        assert [item["id"] for item in broad["priorities"]] == ["C4", "C3"]
        assert [item["state"] for item in broad["results"]] == ["evalue"]*4 + ["non_evalue"]*2
        assert [item["region_id"] for item in broad["annotation_suggestions"]] == ["R-C4", "R-C3", "R-C1", "R-C2"]
        assert all(item["region_id"] and item["action"] for item in broad["plan"])
        assert all("Reprenez" in item["action"] for item in broad["plan"])
        assert len(short["plan"]) == 1 and "Reprends" in short["plan"][0]["action"]
        assert len(short["draft"]) < len(broad["draft"])
        assert short["annotation_suggestions"] == []
        assert client.get(path).json()["copy"] == current
        assert not current["finalized"] and current["score"]["grade"] is None


def populate_class(tmp_path, specifications):
    store = Store(tmp_path)
    store.init()
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(csv=(
            "student_id;nom;prenom;classe\n001;IDENTITE-FICTIVE;Alice;TD\n002;EXEMPLE;Bob;TD\n"
            "003;ABSENCE;Charlie;TD"), year="2026-2027"))
        group_id = one(conn, "SELECT id FROM school_group")["id"]
        students = [row[0] for row in conn.execute("SELECT id FROM student ORDER BY id")]
        instances = []
        for index, (variant, criteria) in enumerate(specifications):
            assessment = create_assessment(conn, AssessmentInput(group_id=group_id, title=f"Évaluation {index}",
                date=f"2026-11-2{index + 1}", profile=PROFILES[0], variant=variant))
            update_rubric(conn, assessment["id"], RubricInput(version=assessment["version"], rubric=criteria))
            copies = []
            for offset, student in enumerate(students[:2]):
                upload = prepare_upload(f"copie-{index}-{offset}.png", printed(f"Copie {index}/{offset}"), store.blobs)
                page = apply_reference_import(conn, assessment["id"], upload, "scan")["page_ids"][0]
                created = create_copy(conn, assessment["id"], CopyInput(student_id=student, complete=True, page_ids=[page]))
                copies.append((created["id"], page))
            instances.append((assessment["id"], copies))
    return store, students, instances


def test_class_synthesis_and_explicit_anonymous_variant_map(tmp_path):
    rubric = [{"id": "C1", "question": "Q1", "label": "Argument", "skill": "Justifier", "max": "1"},
              {"id": "C2", "question": "Q1", "label": "Calcul", "skill": "Calculer", "max": "1"}]
    other = [{"id": "D1", "question": "Q3", "label": "Argument", "skill": "Justifier", "max": "1"}]
    store, students, pairs = populate_class(tmp_path, [("A", rubric), ("B", other)])
    (first, copies_a), (second, copies_b) = pairs
    with browser(store) as client:
        for (copy, page), points in zip(copies_a, [["0", "1"], ["0.5", "0"]], strict=True):
            close_copy(client, copy, page, rubric, points)
        close_copy(client, *copies_b[0], other, ["1"])
        close_copy(client, *copies_b[1], other, ["0"])
        assert client.put(f"/api/v1/assessments/{first}/roster/{students[2]}",
                          json={"attendance": "absent", "version": 1}).status_code == 200
        report = client.get(f"/api/v1/assessments/{first}/report").json()
        assert report["count"] == 2 and report["exclusions"] == {"absent": 1}
        assert {item["skill"] for item in report["skill_matrix"]} == {"Justifier", "Calculer"}
        assert report["recurring_gaps"][0]["criterion_id"] == "C1"
        assert report["recurring_gaps"][0]["count"] == 2
        assert report["differentiating_questions"][0]["question"] == "Q1"
        assert report["class_review_plan"][0]["criterion_id"] == "C1"
        path = f"/api/v1/assessments/{first}/compare-variants"
        mapped = {"other_assessment_id": second, "criteria": [{"left": "C1", "right": "D1"}]}
        comparison = post_json(client, path, mapped)
        assert comparison["criteria"][0]["left"]["count"] == comparison["criteria"][0]["right"]["count"] == 2
        assert client.post(path, json={**mapped, "criteria": []}).status_code == 422
        assert client.post(path, json={**mapped, "criteria": [{"left": "C1", "right": "C1"}]}).status_code == 422
        content = json.dumps([report["skill_matrix"], report["recurring_gaps"], report["class_review_plan"], comparison])
        assert all(token not in content for token in ("Alice", "Bob", "Charlie", "IDENTITE-FICTIVE", "region_id", "copy_id"))


def test_history_surfaces_contextual_proof_interview_and_review_plan(tmp_path):
    rubric = [{"id": "C1", "question": "Q1", "label": "Argument", "skill": "Justifier", "max": "1"}]
    store, students, instances = populate_class(tmp_path, [("A", rubric)]*3)
    with browser(store) as client:
        for (assessment, copies), points in zip(instances, [["0"], ["0.5"], ["1"]], strict=True):
            path = f"/api/v1/assessments/{assessment}"
            current = client.get(path).json()["assessment"]
            assert client.put(path + "/rubric", json={
                "version": current["version"], "rubric": rubric, "question_references": {
                    "Q1": {"exercise": "EX-1", "statement": "Présenter un argument.", "difficulty": "standard"},
                },
            }).status_code == 200
            close_copy(client, *copies[0], rubric, points)
        history = client.get(f"/api/v1/students/{students[0]}/history").json()
        assert {row["difficulty"] for row in history["observations"]} == {"standard"}
        assert all(row["proof"]["text"] and row["snapshot_id"] for row in history["observations"])
        interview = history["interview"]
        assert interview["recent_successes"][0]["assessment_id"] == instances[2][0]
        assert len(interview["recurring_gaps"][0]["observations"]) == 2
        assert interview["contrasts"][0]["difficulty"] == "standard"
        assert interview["review_plan"][0]["skill"] == "Justifier"


def test_history_uses_question_dependencies_to_classify_unobservable_skill(tmp_path):
    """Scénario de l’audit indépendant sur une question dont le prérequis est illisible."""
    rubric = [
        {"id": "C1", "question": "Q1", "label": "Hypothèses", "max": "1", "skill": "Base"},
        {"id": "C2", "question": "Q2", "label": "Démonstration", "max": "1", "skill": "Déduction"},
    ]
    store, copy_id, page_id = copy_from_image(tmp_path, printed("Préambule"), rubric=rubric)
    path = f"/api/v1/copies/{copy_id}"
    with store.transaction(write=True) as conn:
        body = current(conn, copy_id)
        assessment = body["assessment"]
        student_id = body["student"]["id"]
        update_rubric(conn, assessment["id"], AssessmentRubricInput(
            version=assessment["version"], rubric=rubric, question_references={
                "Q1": {"exercise": "E1", "statement": "Établissez les hypothèses."},
                "Q2": {"exercise": "E1", "statement": "Concluez.", "dependencies": ["Q1"]},
            },
        ))
    with browser(store) as client:
        copy = client.get(path).json()["copy"]
        body = patch_copy(client, path, {"version": copy["version"], "regions": [
            {"id": "R1", "page_id": page_id, "box": [.1, .1, .5, .15], "question": "Q1",
             "text": "", "unreadable": True},
        ]})
        assert body["score"]["blocked"] == ["C1", "C2"]
        history = client.get(f"/api/v1/students/{student_id}/history").json()
        deduction = next(item for item in history["skills"] if item["skill"] == "Déduction")
        assert deduction["not_observable"] == 1 and deduction["not_evaluated"] == 0


def test_recurrence_needs_same_observed_family_in_distinct_assessments():
    from atelier.reports import interview_details

    base = {"skill": "Résoudre", "date": "2026-11-22", "points": "0", "max": "1", "proof": {"id": "R1"}}
    isolated = [
        {**base, "assessment_id": 1, "error_kind": "concept"},
        {**base, "assessment_id": 1, "error_kind": "concept"},
        {**base, "assessment_id": 2, "error_kind": "interpretation"},
    ]
    assert not interview_details(isolated)["recurring_gaps"]
    new_observation = {**base, "assessment_id": 3, "error_kind": "concept"}
    confirmed = interview_details([*isolated, new_observation, new_observation])
    assert [(row["skill"], row["error_kind"]) for row in confirmed["recurring_gaps"]] == [("Résoudre", "concept")]
    assert {row["assessment_id"] for row in confirmed["review_plan"][0]["observations"]} == {1, 3}
