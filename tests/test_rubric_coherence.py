from test_assisted_workflow import assigned_copy
from test_receipts import browser


def test_current_reference_status_keeps_independent_questions_available(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        assessment = client.get(f"/api/v1/copies/{copy_id}").json()["assessment"]
        path = f"/api/v1/assessments/{assessment['id']}"
        payload = {"version": assessment["version"], "rubric": [
            {"id": "C1", "question": "Q1", "label": "Résultat", "max": "1.5", "values": ["0", "0.5", "1.5"]},
            {"id": "C2", "question": "Q2", "label": "Propagation", "max": "1", "dependencies": ["C1"]},
            {"id": "C3", "question": "Q3", "label": "Méthode", "max": "2"},
            {"id": "C4", "question": "Q3", "label": "Bonus", "max": "0.5", "bonus": True},
        ], "question_references": {
            "Q1": {"exercise": "A", "statement": "Calculer.", "reference": ""},
            "Q2": {"exercise": "A", "statement": "En déduire.", "reference": "Accepter l’erreur propagée."},
            "Q3": {"exercise": "B", "statement": "Justifier.", "reference": "Deux méthodes admissibles."},
        }}
        preview = client.post(path + "/rubric/impact", json=payload)
        assert preview.status_code == 200, preview.text
        warning = next(item for item in preview.json()["coherence"] if item["code"] == "missing_reference")
        assert warning["question"] == "Q1" and warning["source"] == "Corrigé"
        saved = client.put(path + "/rubric", json=payload).json()
        readiness = client.get(path).json()["reference_status"]
        assert readiness["version"] == saved["version"]
        assert readiness["maximum"] == "4.5" and readiness["bonus"] == "0.5"
        by_question = {item["question"]: item for item in readiness["questions"]}
        assert by_question["Q1"]["missing"] == [{"question": "Q1", "fields": ["Corrigé"]}]
        assert by_question["Q2"]["missing"] == by_question["Q1"]["missing"]
        assert by_question["Q3"]["missing"] == [] and by_question["Q3"]["maximum"] == "2"
        workflow = client.get("/api/v1/workspaces/1/workflow").json()["assessments"][0]
        assert workflow["missing_references"] == 2 and workflow["copies"] == 1


def test_explicit_announced_maximum_remains_versioned_without_reopening_the_copy(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        copy = client.get(f"/api/v1/copies/{copy_id}").json()
        assessment = copy["assessment"]
        path = f"/api/v1/assessments/{assessment['id']}"
        payload = {key: assessment[key] for key in ("version", "subject", "reference", "rubric", "rounding")}
        response = client.put(path + "/rubric", json={**payload, "expected_maximum": "2"})
        assert response.status_code == 200, response.text
        assert response.json()["expected_maximum"] == "2"
        assert response.json()["version"] == assessment["version"] + 1
        assert client.get(path).json()["reference_status"]["declared_maximum"] == "2"
        assert client.get(f"/api/v1/copies/{copy_id}").json()["copy"] == copy["copy"]


def test_preview_reports_explicit_global_and_question_discrepancies_without_writing(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        original = client.get(f"/api/v1/copies/{copy_id}").json()
        assessment = original["assessment"]
        path = f"/api/v1/assessments/{assessment['id']}/rubric"
        subject = "Répondre aux questions.\nTotal général : 5 points"
        reference = "Réponses de référence.\nTotal général : 4 points"
        refs = {"Q1": {"exercise": "EX-1", "statement": "Calculer.\nTotal : 1,5 points",
                       "reference": "Justifier par substitution.\nTotal : 2 points"}}
        payload = {"version": assessment["version"], "subject": subject, "reference": reference,
                   "question_references": refs, "expected_maximum": "3", "rubric": [
                       {"id": "C1", "question": "Q1", "label": "Justifier", "max": "1"},
                       {"id": "C2", "question": "Q1", "label": "justifier  ", "max": "1"},
                       {"id": "C3", "question": "Q2", "label": "Calculer", "max": "1"},
                       {"id": "B1", "question": "Q1", "label": "Bonus méthode", "max": "1", "bonus": True},
                   ]}
        preview = client.post(path + "/impact", json=payload)
        assert preview.status_code == 200, preview.text
        result = preview.json()
        warnings = result["coherence"]
        totals = {(item["question"], item["source"], item["announced"], item["computed"])
                  for item in warnings if item["code"] == "announced_total"}
        assert totals == {(None, "Sujet", "5", "3"), (None, "Corrigé", "4", "3"), ("Q1", "Sujet", "1.5", "2")}
        assert {item["question"] for item in warnings if item["code"] == "source_totals"} == {None, "Q1"}
        duplicate = next(item for item in warnings if item["code"] == "duplicate_label")
        assert duplicate["criteria"] == ["C1", "C2"]
        assert next(item for item in warnings if item["code"] == "missing_reference")["question"] == "Q2"
        assert client.get(f"/api/v1/copies/{copy_id}").json() == original
        assert client.post(path + "/impact", json={**payload, "expected_maximum": "5"}).status_code == 422

        kept = client.put(path, json=payload)
        assert kept.status_code == 200, kept.text
        saved = kept.json()
        assert saved["subject"] == subject and saved["reference"] == reference
        assert saved["question_references"]["Q1"]["reference"] == refs["Q1"]["reference"]
        assert [item["max"] for item in saved["rubric"]] == ["1", "1", "1", "1"]
        assert saved["version"] == assessment["version"] + 1


def test_preview_accepts_equal_decimal_totals_and_explicitly_exclusive_criteria(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        assessment = client.get(f"/api/v1/copies/{copy_id}").json()["assessment"]
        payload = {
            "version": assessment["version"], "subject": "x² = 4\nTotal général : 1,50 point.",
            "reference": "x = 2 ou x = −2.\nTotal général : 1.5 pts\nUn exemple : 12 points possibles.",
            "expected_maximum": "1.5",
            "rubric": [
                {"id": "C1", "question": "Q1", "label": "Méthode", "max": "1", "incompatible": ["C2"]},
                {"id": "C2", "question": "Q1", "label": "Méthode", "max": "0.5"},
            ],
            "question_references": {"Q1": {"exercise": "EX-1", "statement": "Total : 1,5 points",
                                           "reference": "Une piste d'exemple vaut 12 points."}},
        }
        preview = client.post(f"/api/v1/assessments/{assessment['id']}/rubric/impact", json=payload)
        assert preview.status_code == 200, preview.text
        assert preview.json()["coherence"] == []


def test_textual_numeric_conflict_is_localized_and_does_not_overwrite_the_reference(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        original = client.get(f"/api/v1/copies/{copy_id}").json()["assessment"]
        path = f"/api/v1/assessments/{original['id']}/rubric"
        payload = {"version": original["version"], "subject": "Donner le résultat de 2 + 2.",
                   "reference": "Recopier les résultats.", "rubric": original["rubric"],
                   "question_references": {"Q1": {"exercise": "EX-1", "statement": "2 + 2 = 4",
                                                   "reference": "Résultat attendu : 2 + 2 = 5"}}}
        view = client.post(path + "/impact", json=payload)
        assert view.status_code == 200, view.text
        warning, = view.json()["coherence"]
        assert warning["code"] == "numeric_reference" and warning["question"] == "Q1"
        assert warning["source"] == "Corrigé"
        assert client.get(f"/api/v1/copies/{copy_id}").json()["assessment"] == original
        saved = client.put(path, json=payload)
        assert saved.json()["question_references"]["Q1"]["reference"].endswith("2 + 2 = 5")


def test_preview_accepts_scope_labels_but_reports_their_mismatching_values(tmp_path):
    store, copy_id, _ = assigned_copy(tmp_path)
    with browser(store) as client:
        original = client.get(f"/api/v1/copies/{copy_id}").json()
        assessment = original["assessment"]
        path = f"/api/v1/assessments/{assessment['id']}/rubric/impact"
        payload = {"version": assessment["version"], "rubric": assessment["rubric"],
                   "subject": "Faire le calcul.\nTotal : 3 points",
                   "reference": "Appliquer la méthode.\nTotal du corrigé : 2 points",
                   "question_references": {"Q1": {"exercise": "EX-1",
                                                   "statement": "Calculer.\nSous-total : 1 point",
                                                   "reference": "Détailler le calcul.\nTotal de la question : 2 points"}}}
        preview = client.post(path, json=payload)
        assert preview.status_code == 200, preview.text
        warnings = preview.json()["coherence"]
        assert {(item["question"], item["source"], item["announced"], item["computed"])
                for item in warnings if item["code"] == "announced_total"} == {
                    (None, "Sujet", "3", "2"), ("Q1", "Sujet", "1", "2"),
                }
        assert {item["question"] for item in warnings if item["code"] == "source_totals"} == {None, "Q1"}
        assert client.get(f"/api/v1/copies/{copy_id}").json() == original
        ambiguous = client.post(path, json={**payload, "subject": "Partie A\nTotal : 1 point\nPartie B\nTotal : 3 points"})
        assert ambiguous.status_code == 200, ambiguous.text
        assert not any(item["question"] is None for item in ambiguous.json()["coherence"])
