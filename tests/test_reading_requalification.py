import hashlib

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from atelier.grading import Region, blocked, check_proposal
from test_assisted_workflow import assigned_copy
from test_receipts import browser


def region(key, criterion_ids, **update):
    return {"id": key, "page_id": 1, "box": [0.1, 0.1, 0.5, 0.2],
            "kind": "formula", "question": "Q1", "criterion_ids": criterion_ids,
            "text": "x", "validated": False, "impact": 4, **update}


def test_three_ambiguities_hold_their_criteria_and_dependants():
    rubric = {"rubric": [
        {"id": key, "question": "Q1", "dependencies": ["C1"] if key == "C5" else []}
        for key in ("C1", "C2", "C3", "C4", "C5")
    ]}
    copy = {"regions": [region("R1", ["C1"], issue="moins ou plus", alternatives=["−x", "+x"]),
                        region("R2", ["C2"], issue="exposant", alternatives=["x²", "x³"]),
                        region("R3", ["C3"], issue="borne", alternatives=["[0;1]", "[0;1["])]}
    assert blocked(rubric, copy) == {"C1", "C2", "C3", "C5"}
    for index, expected in enumerate(({"C2", "C3"}, {"C3"}, set())):
        copy["regions"][index]["validated"] = True
        assert blocked(rubric, copy) == expected


def test_unreadable_cannot_be_validated_as_observed_text():
    values = region("R1", ["C1"], unreadable=True, issue="illisible")
    values["validated"] = True
    with pytest.raises(ValidationError):
        Region.model_validate(values)


@pytest.mark.parametrize("wrong", [
    {"region_id": "R2", "quote": "x"},
    {"region_id": "R1", "quote": "Texte inventé"},
    {"region_id": "R1", "quote": "x", "observation": "Manque de travail."},
    {"region_id": "R1", "quote": "x", "points": "1", "contradiction": True},
])
def test_rejects_bad_proof_and_unsupported_claims(wrong):
    assessment = {"rubric": [{"id": "C1", "question": "Q1", "max": "2"}]}
    regions = [region("R1", ["C1"]), region("R2", ["C2"])]
    for value in regions:
        value["validated"] = True
    copy = {"regions": regions, "complete": True}
    values = {"criterion_id": "C1", "points": "1", "region_id": "R1", "quote": "x",
              "observation": "Le terme x est écrit.", "contradiction": False, **wrong}
    good = {**values, "region_id": "R1", "quote": "x", "observation": "Le terme x est écrit.", "contradiction": False}
    assert check_proposal(assessment, copy, good)["points"] == "1"
    with pytest.raises(HTTPException):
        check_proposal(assessment, copy, values)


def test_rec07_only_arbitrated_range_is_executed(tmp_path):
    from atelier.jobs import claim
    from atelier.worker import process

    store, copy_id, page_id = assigned_copy(tmp_path)
    route = f"/api/v1/copies/{copy_id}"
    code = "def compte():\n    return len(range(100))"
    alternative = code.replace("100", "10")
    source = {"id": "CODE", "page_id": page_id, "kind": "code", "question": "Q1", "box": [.1,.1,.8,.2],
              "text": alternative, "alternatives": [code], "issue": "10 ou 100", "impact": 4}
    payload = {"region_id": "CODE", "cases": [{"function": "compte", "args": [], "expected": 100}]}
    with browser(store) as client:
        response = client.patch(route, json={"version": 1, "regions": [source]})
        assert response.status_code == 200, response.text
        payload["version"] = response.json()["copy"]["version"]
        assert client.post(route + "/checks/python", json=payload).status_code == 409
        source.update(text=code, validated=True, resolution="Les deux zéros sont visibles.")
        response = client.patch(route, json={"version": payload["version"], "regions": [source]})
        payload["version"] = response.json()["copy"]["version"]
        response = client.post(route + "/checks/python", json=payload)
        assert response.status_code == 202, response.text
        with store.transaction(write=True) as conn:
            task = claim(conn)
        process(store, task)
        result = client.get(f"/api/v1/jobs/{task['id']}").json()["result"]
        assert result["cases"][0]["output"].strip() == "100"
        assert result["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
        assert result["code_sha256"] != hashlib.sha256(alternative.encode()).hexdigest()


def test_stale_python_job_is_not_executed_when_reading_is_reopened(tmp_path, monkeypatch):
    from atelier.jobs import claim
    from atelier.worker import process

    store, copy_id, page_id = assigned_copy(tmp_path)
    path = f"/api/v1/copies/{copy_id}"
    region = {"id":"PY","page_id":page_id,"box":[.1,.1,.5,.2],"question":"Q1","kind":"code",
              "text":"print(10)","validated":True}
    monkeypatch.setattr("atelier.worker.run_python", lambda *_: pytest.fail("un doute nouveau doit empêcher l’exécution"))
    with browser(store) as client:
        initial = client.patch(path, json={"version":1,"regions":[region]}).json()["copy"]
        pending = client.post(path + "/checks/python", json={"version":initial["version"],"region_id":"PY",
                              "cases":[{"input":"","expected":"10\n"}]})
        assert pending.status_code == 202, pending.text
        response = client.patch(path, json={"version":initial["version"],"regions":[
            {**region,"issue":"Doute rouvert","impact":4,"validated":False}]})
        assert response.status_code == 200
        with store.transaction(write=True) as conn:
            task = claim(conn)
        process(store, task)
        assert client.get(f"/api/v1/jobs/{task['id']}").json()["state"] == "failed"


def test_python_job_reopened_during_execution_marks_historical_result(tmp_path, monkeypatch):
    from atelier.jobs import claim
    from atelier.worker import process

    store, copy_id, page_id = assigned_copy(tmp_path)
    path = f"/api/v1/copies/{copy_id}"
    region = {"id": "PY", "page_id": page_id, "box": [.1, .1, .5, .2], "question": "Q1", "kind": "code",
              "text": "print(10)", "validated": True}
    with browser(store) as client:
        initial = client.patch(path, json={"version": 1, "regions": [region]}).json()["copy"]
        response = client.post(path + "/checks/python", json={"version": initial["version"], "region_id": "PY",
                               "cases": [{"input": "", "expected": "10\n"}]})
        assert response.status_code == 202
        with store.transaction(write=True) as conn:
            task = claim(conn)

        def reopen_during_run(code, _cases, *, check_pending):
            assert code == region["text"]
            check_pending()
            patch = client.patch(path, json={"version": initial["version"], "regions": [
                {**region, "issue": "Doute rouvert", "impact": 4, "validated": False}]})
            assert patch.status_code == 200
            return {"code_sha256": hashlib.sha256(code.encode()).hexdigest(), "cases": [{"passed": True}]}

        monkeypatch.setattr("atelier.worker.run_python", reopen_during_run)
        process(store, task)
        finished = client.get(f"/api/v1/jobs/{task['id']}").json()
        assert finished["state"] == "failed" and "obsolète" in finished["error"]
        assert finished["result"]["code_sha256"] == hashlib.sha256(region["text"].encode()).hexdigest()


def test_one_retouched_region_does_not_invalidate_independent_criterion_same_question(tmp_path):
    from atelier.assessment_routes import update_rubric
    from atelier.copies import get_copy
    from atelier.grading import RubricInput

    store, copy_id, page_id = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        item = get_copy(conn, copy_id)
        update_rubric(conn, item["assessment_id"], RubricInput(version=2, rubric=[
            {"id":"C1","question":"Q1","label":"Borne","max":"1"},
            {"id":"C2","question":"Q1","label":"Exposant","max":"1"}]))
    route = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        version = client.get(route).json()["copy"]["version"]
        regions = [{**region("R1", ["C1"]), "page_id":page_id, "text":"[0;1]", "validated":True},
                   {**region("R2", ["C2"]), "page_id":page_id, "text":"x²", "validated":True}]
        response = client.patch(route, json={"version": version,"regions":regions})
        assert response.status_code == 200, response.text
        state = response.json()["copy"]
        for key, proof in (("C1","R1"),("C2","R2")):
            response = client.post(route + "/decisions", json={"version":state["version"],"criterion_id":key,
                                   "region_id":proof,"points":"1","motive":"Preuve visible."})
            assert response.status_code == 200, response.text
            state = response.json()["copy"]
        regions[0].update(validated=False, issue="Borne à relire")
        corrected = client.patch(route, json={"version":state["version"],"regions":regions}).json()["copy"]
        assert corrected["score"]["blocked"] == ["C1"]
        assert corrected["decisions"]["C2"] == state["decisions"]["C2"]
        assert corrected["decisions"]["C1"]["status"] == "a_revoir"


def test_teacher_can_neutralize_one_unreadable_criterion_with_explicit_reason(tmp_path):
    from atelier.assessment_routes import update_rubric
    from atelier.copies import current
    from atelier.grading import RubricInput

    store, copy_id, page_id = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        reference = current(conn, copy_id)["assessment"]
        update_rubric(conn, reference["id"], RubricInput(version=reference["version"], rubric=[
            {"id": "C1", "question": "Q1", "label": "Symbole", "max": "1",
             "rules": "Après vérification de la copie complète, neutraliser si le symbole est illisible."},
            {"id": "C2", "question": "Q1", "label": "Méthode", "max": "1"},
        ]))
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        state = client.get(path).json()["copy"]
        regions = [
            {**region("R1", ["C1"]), "page_id": page_id, "text": "", "unreadable": True, "issue": "Symbole illisible"},
            {**region("R2", ["C2"]), "page_id": page_id, "text": "Calcul posé.", "validated": True},
        ]
        read = client.patch(path, json={"version": state["version"], "regions": regions}).json()["copy"]
        score = client.post(path + "/decisions", json={"version": read["version"], "criterion_id": "C2",
                            "region_id": "R2", "points": "1", "motive": "Méthode visible."}).json()["copy"]
        assert score["score"]["blocked"] == ["C1"] and score["score"]["grade"] is None
        neutralize = {"version": score["version"], "criterion_id": "C1", "points": None, "neutralized": True}
        assert client.post(path + "/decisions", json=neutralize).status_code >= 400
        result = client.post(path + "/decisions", json={
            **neutralize, "motive": "La copie est complète et le barème autorise la neutralisation du symbole illisible."})
        assert result.status_code == 200, result.text
        decided = result.json()["copy"]
        assert decided["regions"][0]["unreadable"] is True
        assert decided["decisions"]["C1"]["status"] == "neutralise"
        assert decided["score"]["maximum"] == "1" and decided["score"]["grade"] == "20.00"
        reopened = client.patch(path, json={"version": decided["version"], "regions": [
            {**regions[0], "unreadable": False, "text": "x²", "validated": True}, regions[1],
        ]}).json()["copy"]
        assert reopened["score"]["grade"] is None
        assert reopened["decisions"]["C1"]["status"] == "a_revoir"


def test_compound_scan_marks_preserve_source_and_do_not_complete_unreadable_figure(tmp_path):
    import io

    from reportlab.pdfgen.canvas import Canvas

    source_pdf = io.BytesIO()
    scan = Canvas(source_pdf)
    scan.drawString(65, 716, "x = 1")
    scan.line(63, 721, 108, 721)
    scan.drawString(430, 717, "correction dans la marge")
    scan.rect(65, 535, 375, 87)
    scan.line(65, 577, 440, 577)
    scan.line(143, 535, 143, 622)
    scan.drawString(79, 598, "x")
    scan.drawString(79, 552, "f")
    scan.line(180, 545, 235, 565)
    scan.setStrokeGray(.93)
    scan.ellipse(80, 310, 312, 460)
    scan.showPage()
    scan.save()
    store, copy, page = assigned_copy(tmp_path, raw=source_pdf.getvalue())
    path = f"/api/v1/copies/{copy}"
    page_path = f"/api/v1/pages/{page}/image"
    regions = [
        dict(id="annulee", page_id=page, kind="formula", question="Q1", box=[.1,.13,.13,.04],
             crossed_out=True, text="x = 1", validated=True),
        dict(id="marge", page_id=page, kind="text", question="Q1", box=[.68,.13,.29,.04], continued=True,
             margin=True, continuation="annulee", text="correction dans la marge", validated=True),
        dict(id="variations", page_id=page, kind="table", question="Q1", box=[.10,.25,.66,.13],
             text="x\nf ↗", validated=True),
        dict(id="figure", page_id=page, kind="figure", question="Q1", box=[.1,.44,.46,.20],
             text="", unreadable=True, issue="Figure trop pâle", impact=4),
    ]
    with browser(store) as client:
        original = client.get(page_path).content
        saved = client.patch(path, json={"version":1,"regions":regions})
        assert saved.status_code == 200, saved.text
        record = client.get(path).json()["copy"]
        first, margin, table, last = record["regions"]
        assert first["crossed_out"] and first["text"] == "x = 1"
        assert margin["margin"] and margin["continuation"] == "annulee"
        assert table["kind"] == "table" and table["text"] == "x\nf ↗"
        assert last["page_id"] == page and last["text"] == "" and last["unreadable"]
        assert record["score"]["grade"] is None and record["score"]["blocked"] == ["C1"]
        assert client.post(path + "/finalize", json={"version":record["version"]}).status_code == 409
        assert client.get(page_path).content == original
