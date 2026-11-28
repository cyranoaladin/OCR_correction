import json

from atelier.assessment_routes import update_rubric
from atelier.assistance import plan, still_current
from atelier.copies import CopyPatch, current, patch_copy, record_decision
from atelier.grading import DecisionInput, RubricInput
from test_pap import apply_conditions, document, fixture, measure, upload
from test_receipts import browser


def test_oral_constat_requires_matching_criterion_and_explicit_human_points(tmp_path):
    store, copy_id, page, assessment_id, _ = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        assessment = current(conn, copy_id)["assessment"]
        update_rubric(conn, assessment_id, RubricInput(version=assessment["version"],
            subject=assessment["subject"], reference=assessment["reference"],
            rubric=[{**item, **({"evidence_mode": "oral"} if item["id"] == "C1" else {})}
                    for item in assessment["rubric"]]))
        copy = current(conn, copy_id)["copy"]
        copy = patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=[
            {"id": "R2", "page_id": page, "box": [.1,.3,.4,.1], "question": "Q2", "text": "Signe +", "validated": True},
        ]))["copy"]
        copy = record_decision(conn, copy_id, DecisionInput(version=copy["version"], criterion_id="C2",
            points="1", region_id="R2", motive="Signe vérifié."))["copy"]
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        client.get("/")
        oral = path + "/oral-evidence/"
        fields = {"version": copy["version"], "observed_on": "2026-11-21",
                  "response": "PREUVE-ORALE-FICTIVE : distingue les deux racines.", "confirmed": True}
        assert client.put(oral + "C2", json=fields).status_code == 422
        assert client.post(path + "/decisions", json={"version": copy["version"], "criterion_id": "C1",
            "points": "0", "motive": "Sans preuve."}).status_code == 422
        evidence = client.put(oral + "C1", json=fields)
        assert evidence.status_code == 200, evidence.text
        observed = evidence.json()["copy"]
        assert "C1" not in observed["decisions"]
        proof = observed["oral_evidence"]["C1"]
        assert proof["version"] == observed["version"]
        data = {"version": observed["version"], "criterion_id": "C1", "points": "1.5",
                "motive": "Explication correcte.", "oral_evidence_version": proof["version"]}
        decision = client.post(path + "/decisions", json=data)
        assert decision.status_code == 200, decision.text
        assert decision.json()["copy"]["score"]["total"] == "2.5"
        snapshot = client.post(path + "/finalize", json={"version": decision.json()["copy"]["version"]}).json()
        assert snapshot["copy"]["oral_evidence"]["C1"]["response"] == fields["response"]
        assert snapshot["copy"]["decisions"]["C1"]["oral_evidence_version"] == proof["version"]
        export = client.get(path + "/export")
        assert export.status_code == 200
        import pypdfium2
        with pypdfium2.PdfDocument(export.content) as pdf:
            assert "PREUVE-ORALE-FICTIVE" in pdf[len(pdf) - 1].get_textpage().get_text_range()
        report = client.get(f"/api/v1/students/{snapshot['student']['id']}/history").json()
        oral_proof = next(item["proof"] for item in report["observations"] if item["criterion_id"] == "C1")
        assert oral_proof["kind"] == "oral" and oral_proof["version"] == proof["version"]
        with store.transaction() as conn:
            prepared = plan(store, conn, copy_id, source={"kind": "grade"})
            assert prepared["criterion_ids"] == ["C2"]
            assert "PREUVE-ORALE" not in json.dumps(prepared)
        revise = client.put(oral + "C1", json={**fields, "version": client.get(path).json()["copy"]["version"],
            "response": "FICTIF : précisions après vérification."}).json()["copy"]
        assert revise["oral_evidence"]["C1"]["version"] > proof["version"]
        assert revise["decisions"]["C1"]["status"] == "a_revoir"
        assert revise["decisions"]["C2"]["status"] == "evalue"
        assert revise["final_id"] is None
        with store.transaction() as conn:
            history = current(conn, copy_id)["snapshots"]
            assert history[0]["id"] == snapshot["id"]
            assert still_current(store, conn, copy_id, prepared)


def test_historical_pap_reassignment_retires_old_link_and_only_dependent_rule(tmp_path):
    from atelier.school import CsvInput, import_csv

    store, copy_id, page, assessment, student = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n002;FICTIF;Camille;1A", year="2026-2027"))
        other = conn.execute("SELECT id FROM student WHERE student_id='002'").fetchone()["id"]
        copy = current(conn, copy_id)["copy"]
        patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=[
            {"id": "R1", "page_id": page, "box": [.1,.1,.4,.1], "question": "Q1", "text": "Phrase", "validated": True},
            {"id": "R2", "page_id": page, "box": [.1,.3,.4,.1], "question": "Q2", "text": "Signe +", "validated": True},
        ]))
    with browser(store) as client:
        client.get("/")
        old_path, paper = document(client, student)
        spelling = measure(client, old_path, category="spelling").json()
        url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
        _, old_application = apply_conditions(client, url, {"version": 0, "status": "confirmed", "variant": "A",
            "items": [{"measure_id": spelling["id"], "measure_version": 1, "actual": "applied", "criterion_id": "C1"}]})
        with store.transaction(write=True) as conn:
            from atelier.copies import finalize
            copy = current(conn, copy_id)["copy"]
            for key, region in (("C1", "R1"), ("C2", "R2")):
                copy = record_decision(conn, copy_id, DecisionInput(version=copy["version"], criterion_id=key,
                    region_id=region, points="1", motive="Preuve observée."))["copy"]
            snapshot = finalize(conn, copy_id, copy["version"])
            queued = [plan(store, conn, copy_id, source={"kind": "grade", "question": key}) for key in ("Q1", "Q2")]
        review = old_path + "/reassignment"
        request = {"version": paper["version"], "target_student_id": other, "reason": "Contrôle d’identifiant fictif.",
                   "identity_confirmed": True}
        preview = client.post(review + "/preview", json=request)
        assert preview.status_code == 200, preview.text
        impact = preview.json()
        assert impact["applications"][0]["affected_criteria"] == ["C1"]
        assert impact["applications"][0]["copies"][0]["snapshot_obsolete"]
        assert client.get(old_path + "/pages/1").status_code == 200
        confirmed_data = {**request, "token": impact["token"]}
        assert client.post(review + "/confirm", json={**confirmed_data, "reason": "Autre motif."}).status_code == 409
        key = {"Idempotency-Key": "pap-dissocation-fictive"}
        confirmed = client.post(review + "/confirm", json=confirmed_data, headers=key)
        assert confirmed.status_code == 200, confirmed.text
        assert client.post(review + "/confirm", json=confirmed_data, headers=key).json() == confirmed.json()
        receipt = confirmed.json()
        assert receipt["document"]["id"] != paper["id"]
        assert client.get(old_path).status_code == 404
        assert client.get(old_path + "/original").status_code == 404
        assert client.get(old_path + "/pages/1").status_code == 404
        assert upload(client, candidate=str(student)).status_code == 410
        target = f"/api/v1/pap/1/documents/{receipt['document']['id']}"
        assert client.get(target + "/original").status_code == 200
        assert client.get(target).json()["measures"][0]["state"] == "to_review"
        assert client.get(url).json()["saved"]["items"] == []
        assert client.get(url).json()["status"] == "needs_reassessment"
        certificate = client.get(url + "/history").json()["dissociations"][0]
        assert certificate["previous_document"] == paper["id"]
        assert certificate["version"] == paper["version"]
        assert receipt["document"]["id"] not in json.dumps(certificate)
        with store.transaction() as conn:
            body = current(conn, copy_id)
            modified = body["copy"]
            assert modified["decisions"]["C1"]["status"] == "a_revoir"
            assert modified["decisions"]["C2"]["status"] == "evalue"
            assert modified["final_id"] is None
            assert body["snapshots"][0]["id"] == snapshot["id"]
            assert old_application["items"][0]["source"] == paper["id"]
            assert not still_current(store, conn, copy_id, queued[0])
            assert still_current(store, conn, copy_id, queued[1])


def test_entirely_oral_evaluation_accepts_no_scan_and_requires_a_human_decision(tmp_path):
    from atelier.assessment_routes import AssessmentInput, create_assessment

    store, copy, _, _, student = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        ordinary = current(conn, copy)["assessment"]
        assessment = create_assessment(conn, AssessmentInput(group_id=ordinary["group_id"],
            title="Interrogation orale fictive", date=ordinary["date"], profile=ordinary["profile"]))
        update_rubric(conn, assessment["id"], RubricInput(version=assessment["version"], rubric=[
            {"id": "O1", "question": "Q1", "label": "Explication orale", "max": "1", "evidence_mode": "oral"},
        ]))
    with browser(store) as client:
        client.get("/")
        copied = client.post(f"/api/v1/assessments/{assessment['id']}/copies",
            json={"student_id": student, "page_ids": [], "complete": True})
        assert copied.status_code == 200, copied.text
        path = f"/api/v1/copies/{copied.json()['id']}"
        state = client.get(path).json()["copy"]
        assert state["page_ids"] == []
        assert client.post(path + "/finalize", json={"version": state["version"]}).status_code == 409
        fields = {"version": state["version"], "observed_on": "2026-11-21", "response": "Explique sa stratégie.",
                  "confirmed": True}
        key = {"Idempotency-Key": "preuve-orale-fictive"}
        evidence = client.put(path + "/oral-evidence/O1", json=fields, headers=key).json()["copy"]
        replay = client.put(path + "/oral-evidence/O1", json=fields, headers=key)
        assert replay.json()["copy"]["version"] == evidence["version"]
        assert evidence["score"]["grade"] is None
        proof = evidence["oral_evidence"]["O1"]
        decision = client.post(path + "/decisions", json={"version": evidence["version"], "criterion_id": "O1",
            "points": "1", "motive": "Explique sa stratégie.", "oral_evidence_version": proof["version"]})
        assert decision.status_code == 200, decision.text
        signed = client.post(path + "/finalize", json={"version": decision.json()["copy"]["version"]})
        assert signed.status_code == 200, signed.text
        assert signed.json()["score"]["grade"] == "20.00"


def test_dissociation_of_withdrawn_question_requires_variant_review_without_erasing_points(tmp_path):
    from atelier.assessment_routes import AssessmentInput, create_assessment
    from atelier.copies import CopyInput, create_copy, finalize
    from atelier.documents import prepare_upload
    from atelier.worker import apply_import
    from test_workflow import multi_pdf

    store, copy, page, baseline, student = fixture(tmp_path)
    originals = prepare_upload("version-fictive.pdf", multi_pdf(), store.blobs)
    with store.transaction(write=True) as conn:
        ordinary = current(conn, copy)["assessment"]
        adapted = create_assessment(conn, AssessmentInput(group_id=ordinary["group_id"],
            title="Vérification variante fictive", date=ordinary["date"], variant="B", profile=ordinary["profile"]))
        update_rubric(conn, adapted["id"], RubricInput(version=adapted["version"], rubric=[
            {"id": "C1", "question": "Q1", "label": "Démarche", "max": "2"},
        ]))
        adapted_page = apply_import(conn, adapted["id"], originals, "scan")["page_ids"][0]
        candidate = create_copy(conn, adapted["id"], CopyInput(student_id=student, page_ids=[adapted_page], complete=True))
        candidate = record_decision(conn, candidate["id"], DecisionInput(
            version=candidate["version"], criterion_id="C1", points="0", motive="Réponse écrite absente."))["copy"]
    with browser(store) as client:
        client.get("/")
        source, document_data = document(client, student)
        withdrawal = measure(client, source, category="withdrawn_question").json()
        url = f"/api/v1/pap/1/assessments/{adapted['id']}/students/{student}"
        apply_conditions(client, url, {"version": 0, "status": "confirmed", "variant": "B", "base_assessment_id": baseline,
            "items": [{"measure_id": withdrawal["id"], "measure_version": 1, "question": "Q2", "actual": "applied"}]})
        with store.transaction(write=True) as conn:
            old = finalize(conn, candidate["id"], candidate["version"])
        disassociate = {"version": document_data["version"], "target_student_id": None, "reason": "Identité à établir."}
        preview = client.post(source + "/reassignment/preview", json=disassociate).json()
        assert preview["applications"][0]["variant_review"]
        assert preview["applications"][0]["affected_criteria"] == []
        confirmed = client.post(source + "/reassignment/confirm", json={**disassociate, "token": preview["token"]})
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["document"]["association"] == "uncertain"
        current_path = f"/api/v1/copies/{candidate['id']}"
        view = client.get(current_path).json()["copy"]
        assert view["final_id"] is None and view["score"]["grade"] is None and view["variant_needs_review"]
        assert view["decisions"]["C1"]["status"] == "evalue" and view["decisions"]["C1"]["points"] == "0"
        assert client.post(current_path + "/finalize", json={"version": view["version"]}).status_code == 409
        apply_conditions(client, url, {"version": 2, "status": "no_applicable", "variant": "B",
            "reason": "La variante B a été confirmée pour cette situation."})
        renewed = client.post(current_path + "/finalize", json={"version": view["version"]})
        assert renewed.status_code == 200
        assert renewed.json()["score"]["grade"] == old["score"]["grade"]
