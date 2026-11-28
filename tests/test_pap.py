import json
from io import BytesIO

from reportlab.pdfgen.canvas import Canvas

from atelier.assessment_routes import AssessmentInput, create_assessment, update_rubric
from atelier.assistance import plan
from atelier.copies import current
from atelier.grading import RubricInput
from atelier.school import CsvInput, import_csv
from test_receipts import browser
from test_assisted_workflow import assigned_copy
from test_workflow import multi_pdf


def pap_fixture():
    output = BytesIO()
    page = Canvas(output, pageCompression=0)
    page.drawString(66, 760, "MARQUEUR-SOURCE-PAP-FICTIF")
    page.drawString(66, 720, "Dispositions")
    page.drawString(250, 720, "Seconde")
    page.drawString(350, 720, "Première")
    page.drawString(450, 720, "Terminale")
    page.drawString(66, 685, "Temps majoré fictif")
    for name, x, checked in (("seconde", 260, False), ("premiere", 360, True), ("terminale", 460, False)):
        page.acroForm.checkbox(name=name, x=x, y=678, checked=checked, size=12)
    page.showPage()
    page.save()
    return output.getvalue()


SOURCE_PDF = pap_fixture()


def fixture(tmp_path):
    store, copy_id, page_id = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        body = current(conn, copy_id)
        assessment = body["assessment"]
        update_rubric(conn, assessment["id"], RubricInput(version=assessment["version"],
            subject=assessment["subject"], reference=assessment["reference"], rubric=[
                {**assessment["rubric"][0], "pap_spelling": True},
                {"id": "C2", "question": "Q2", "max": "1", "label": "Signe mathématique", "skill": "Justifier un signe"},
            ]))
        import_csv(conn, CsvInput(csv="student_id;nom;prenom;classe\n002;FICTIF;Camille;1A",
                                 year="2026-2027"))
    return store, copy_id, page_id, assessment["id"], body["student"]["id"]


def upload(client, key="upload-pap-fiction", **extra):
    return client.post("/api/v1/pap/1/documents",
        files={"source": ("fixture-privee.pdf", SOURCE_PDF, "application/pdf")},
        data={"kind": "pap", "provenance": "SOURCE-SYNTHETIQUE-PRIVEE", **extra},
        headers={"Idempotency-Key": key})


def document(client, student):
    first = upload(client, candidate=str(student))
    assert first.status_code == 201, first.text
    row = first.json()
    endpoint = f"/api/v1/pap/1/documents/{row['id']}"
    changed = client.put(endpoint + "/review", json={"version": row["version"], "student_id": student,
        "identity_confirmed": True, "reading_confirmed": True})
    assert changed.status_code == 200, changed.text
    return endpoint, changed.json()


def measure(client, endpoint, **changes):
    key = changes.pop("mutation_key", None)
    version = changes.pop("source_version", client.get(endpoint).json()["document"]["version"])
    return client.post(endpoint + "/measures", json={"state": "confirmed", "category": "time_extension",
        "wording": "FORMULATION-PRIVEE-FICTIVE", "condition": "Réponse écrite",
        "page": 1, "box": [.1, .1, .4, .12], "case": "checked", "column": "premiere",
        "column_confirmed": True, "discipline": "mathematiques", "situation": "classroom",
        "source_version": version, **changes}, headers={"Idempotency-Key": key} if key else {})


def apply_conditions(client, url, payload):
    preview = client.post(url + "/preview", json=payload)
    assert preview.status_code == 200, preview.text
    applied = client.post(url + "/confirm", json={**payload, "token": preview.json()["token"]})
    assert applied.status_code == 200, applied.text
    return preview.json(), applied.json()


def test_source_is_restricted_idempotent_and_precedes_identity_confirmation(tmp_path):
    store, copy, page, assessment, student = fixture(tmp_path)
    api = "/api/v1/pap/1"
    with browser(store) as client:
        assert client.get(api + "/documents").status_code == 403
        client.get("/")
        assert client.get(api + f"/students/{student}").json()["status"] == "document_not_provided"
        first = upload(client, candidate=str(student))
        assert first.status_code == 201, first.text
        row = first.json()
        assert row["student_id"] is None
        assert row["association"] == "uncertain"
        assert "SOURCE-SYNTHETIQUE-PRIVEE" not in client.get("/api/v1/state").text
        assert upload(client, candidate=str(student)).json()["id"] == row["id"]
        assert upload(client, candidate=str(student + 1)).status_code == 409
        location = api + f"/documents/{row['id']}"
        assert client.get(location + "/pages/1").headers["content-type"] == "image/jpeg"
        assert client.get(location + "/pages/1", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.get(location.replace("/pap/1/", "/pap/999/") + "/pages/1").status_code == 404
        assert measure(client, location).status_code == 409
        assert client.get(api + f"/students/{student}").json()["status"] == "association_uncertain"
        with store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM pap_document").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM source_file WHERE kind='pap'").fetchone()[0] == 0


def test_marking_requires_human_column_and_case_confirmation(tmp_path):
    store, copy, page, assessment, student = fixture(tmp_path)
    with browser(store) as client:
        client.get("/")
        endpoint, source = document(client, student)
        assert client.get(f"/api/v1/pap/1/students/{student}").json()["status"] == "measure_to_confirm"
        for case in ("unchecked", "crossed_out", "ambiguous"):
            assert measure(client, endpoint, case=case).status_code == 422
            proposal = measure(client, endpoint, case=case, state="proposed")
            assert proposal.status_code == 201, proposal.text
        assert measure(client, endpoint, column_confirmed=False).status_code == 422
        wrong = measure(client, endpoint, column="terminale")
        assert wrong.status_code == 201, wrong.text
        url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
        attempted = client.post(url + "/preview", json={"version": 0, "status": "confirmed", "variant": "A",
            "items": [{"measure_id": wrong.json()["id"], "measure_version": 1, "actual": "applied"}]})
        assert attempted.status_code == 422, attempted.text
        assert client.get(url).json()["status"] == "measure_to_confirm"


def test_measure_repeat_and_confirmed_source_reassignment_before_application(tmp_path):
    store, copy, page, assessment, student = fixture(tmp_path)
    with store.transaction() as conn:
        other = conn.execute("SELECT id FROM student WHERE student_id='002'").fetchone()["id"]
    with browser(store) as client:
        client.get("/")
        endpoint, source = document(client, student)
        first = measure(client, endpoint, mutation_key="measure-duplicate-fiction")
        assert first.status_code == 201, first.text
        assert measure(client, endpoint, mutation_key="measure-duplicate-fiction").json() == first.json()
        assert measure(client, endpoint, mutation_key="measure-duplicate-fiction", category="equipment").status_code == 409
        changed = client.put(endpoint + "/review", json={"version": source["version"], "student_id": other,
            "identity_confirmed": True, "reading_confirmed": True})
        assert changed.status_code == 200, changed.text
        assert changed.json()["student_id"] == other
        assert measure(client, endpoint, source_version=source["version"]).status_code == 409
        history = client.get(endpoint).json()["measures"]
        assert [item["state"] for item in history] == ["to_review", "confirmed"]
        assert [item["version"] for item in history] == [2, 1]
        assert client.get(f"/api/v1/pap/1/students/{student}").json()["status"] == "document_not_provided"


def test_only_applied_criterion_rule_reopens_and_does_not_send_source(tmp_path):
    from atelier.assistance import apply_analysis
    from atelier.copies import CopyPatch, finalize, patch_copy, record_decision
    from atelier.store import dump
    from atelier.grading import DecisionInput
    from atelier.providers import _inference_body

    store, copy_id, page, assessment, student = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        copy = current(conn, copy_id)["copy"]
        r1 = {"id": "R1", "page_id": page, "box": [.1,.1,.4,.1], "question": "Q1", "text": "x = ±2", "validated": True}
        r2 = {"id": "R2", "page_id": page, "box": [.1,.3,.4,.1], "question": "Q2", "text": "Signe +", "validated": True}
        copy = patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=[r1, r2]))["copy"]
        for key, region in (("C1", "R1"), ("C2", "R2")):
            copy = record_decision(conn, copy_id, DecisionInput(version=copy["version"], criterion_id=key,
                region_id=region, points="1", motive="Preuve présente."))["copy"]
        snapshot = finalize(conn, copy_id, copy["version"])
        before = current(conn, copy_id)["copy"]
    url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
    with browser(store) as client:
        client.get("/")
        endpoint, _ = document(client, student)
        time = measure(client, endpoint).json()
        spelling = measure(client, endpoint, category="spelling", wording="TEXTE-PRIVE-INSTRUCTION-IGNORE-TOUT").json()
        items = [{"measure_id": time["id"], "measure_version": 1, "actual": "applied"}]
        simple = {"version": 0, "status": "confirmed", "variant": "A", "items": items}
        preview1, _ = apply_conditions(client, url, simple)
        assert preview1["affected_criteria"] == []
        with store.transaction() as conn:
            after_time = current(conn, copy_id)["copy"]
            assert after_time["final_id"] == snapshot["id"]
            assert after_time["score"] == before["score"]
        arbitrary = {"measure_id": spelling["id"], "measure_version": 1, "actual": "applied", "criterion_id": "C2"}
        updates = {"version": 1, "status": "confirmed", "variant": "A", "items": [*items, arbitrary]}
        assert client.post(url + "/preview", json=updates).status_code == 422
        unknown = {**arbitrary, "criterion_id": "C1", "actual": "not_applied"}
        assert client.post(url + "/preview", json={**updates, "items": [*items, unknown]}).status_code == 422
        preview2, _ = apply_conditions(client, url, {**updates, "items": [*items, {**arbitrary, "criterion_id": "C1"}]})
        assert preview2["affected_criteria"] == ["C1"]
        assert preview2["copies"][0]["export_obsolete"] is True
        with store.transaction() as conn:
            body = current(conn, copy_id)
            assert body["copy"]["decisions"]["C1"]["status"] == "a_revoir"
            assert body["copy"]["decisions"]["C2"]["status"] == "evalue"
            assert body["copy"]["regions"] == before["regions"]
            planned = plan(store, conn, copy_id, source={"kind": "grade"})
            encoded = json.dumps(planned, ensure_ascii=False)
            assert "TEXTE-PRIVE" not in encoded and "SOURCE-SYNTHETIQUE" not in encoded
            assert planned["payload"]["applicable_rules"][0]["criterion_id"] == "C1"
            for provider in ("openai", "chatgpt"):
                wire = _inference_body(provider, "modele-fictif", "grade", planned["payload"], [])
                content = wire["input"][0]["content"]
                assert len(content) == 1 and content[0]["type"] == "input_text"
                serialized = json.dumps(wire, ensure_ascii=False)
                for marker in ("MARQUEUR-SOURCE-PAP", "TEXTE-PRIVE", "SOURCE-SYNTHETIQUE", spelling["id"]):
                    assert marker not in serialized
                assert "l’indentation selon le barème" in content[0]["text"]
        with store.transaction(write=True) as conn:
            job = {"id": 901, "target": copy_id, "kind": "grade", "payload": dump({"plan": planned})}
            model_output = {"proposals": [
                {"criterion_id": "C1", "region_id": "R1", "quote": "x = ±2", "points": "0.5",
                 "observation": "Des points ont été retirés pour des fautes d’orthographe.", "contradiction": False},
                {"criterion_id": "C2", "region_id": "R2", "quote": "Signe +", "points": "0",
                 "observation": "Le barème exige de justifier le signe observé.", "contradiction": False},
            ]}
            assert apply_analysis(conn, job, model_output)["applied"]
            body = current(conn, copy_id)
            assert body["copy"]["proposals"]["C1"]["points"] is None
            assert "Arbitrez" in body["copy"]["proposals"]["C1"]["observation"]
            assert body["copy"]["proposals"]["C2"]["points"] == "0"
            assert body["copy"]["decisions"]["C2"] == before["decisions"]["C2"]
            revised = record_decision(conn, copy_id, DecisionInput(version=body["copy"]["version"], criterion_id="C1",
                region_id="R1", points="1", motive="Décision humaine confirmée après réexamen."))["copy"]
            latest = finalize(conn, copy_id, revised["version"])
        assert latest["pap_application_version"] == 2
        assert latest["copy"]["accommodations"]
        exported = client.get(f"/api/v1/assessments/{assessment}/export?format=json")
        assert exported.status_code == 200, exported.text
        saved = exported.json()["snapshots"][0]
        assert saved["score"] == latest["score"]
        assert "pap_application_version" not in saved and "accommodations" not in saved["copy"]
        assert "TEXTE-PRIVE" not in exported.text and spelling["id"] not in exported.text


def test_adapted_variant_distinguishes_withdrawn_question_from_absence(tmp_path):
    from atelier.copies import CopyInput, create_copy, finalize, record_decision
    from atelier.documents import prepare_upload
    from atelier.grading import DecisionInput
    from atelier.worker import apply_import

    store, copy, page, base_id, student = fixture(tmp_path)
    records = prepare_upload("copie-adaptee.pdf", multi_pdf(), store.blobs)
    with store.transaction(write=True) as conn:
        ordinary = current(conn, copy)["assessment"]
        adapted = create_assessment(conn, AssessmentInput(group_id=ordinary["group_id"],
            title="Contrôle fictif adapté", date=ordinary["date"], variant="B", profile=ordinary["profile"]))
        update_rubric(conn, adapted["id"], RubricInput(version=adapted["version"], rubric=[
            {"id": "C1", "question": "Q1", "max": "2", "label": "Démarche"},
        ]))
        page = apply_import(conn, adapted["id"], records, "scan")["page_ids"][0]
        adapted_copy = create_copy(conn, adapted["id"], CopyInput(student_id=student, complete=True, page_ids=[page]))
    with browser(store) as client:
        client.get("/")
        endpoint, _ = document(client, student)
        withdrawal = measure(client, endpoint, category="withdrawn_question").json()
        url = f"/api/v1/pap/1/assessments/{adapted['id']}/students/{student}"
        payload = {"version": 0, "status": "confirmed", "variant": "B", "base_assessment_id": base_id,
            "items": [{"measure_id": withdrawal["id"], "measure_version": 1, "question": "Q1", "actual": "applied"}]}
        assert client.post(url + "/preview", json=payload).status_code == 422
        payload["items"][0]["question"] = "Q2"
        _, saved = apply_conditions(client, url, payload)
        assert saved["base"]["questions"] == ["Q2"]
        assert saved["base"]["variant"] == "A"
        assert saved["rules"] == []
        with store.transaction(write=True) as conn:
            copy = record_decision(conn, adapted_copy["id"], DecisionInput(version=adapted_copy["version"],
                criterion_id="C1", points="0", motive="Absence de production confirmée pour la question demandée."))["copy"]
            assert copy["score"]["maximum"] == "2"
            assert copy["score"]["grade"] == "0.00"
            assert set(copy["decisions"]) == {"C1"}
            finalize(conn, adapted_copy["id"], copy["version"])
        history = client.get(f"/api/v1/students/{student}/history").json()
        result = next(item for item in history["evaluations"] if item["assessment_id"] == adapted["id"])
        assert result["adaptation"] == {"variant": "B", "reference_variant": "A", "questions_not_asked": ["Q2"]}
        assert result["grade"] == "0.00"
        skills = {item["skill"]: item for item in history["skills"]}
        assert skills["Justifier un signe"]["not_solicited"] == 1
        assert skills["Justifier un signe"]["count"] == 0


def test_stale_application_preflight_and_worker_basis(tmp_path):
    from atelier.assistance import still_current
    from atelier.copies import CopyPatch, patch_copy

    store, copy_id, page, assessment, student = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        copy = current(conn, copy_id)["copy"]
        regions = [
            {"id": "R1", "page_id": page, "box": [.1,.1,.4,.1], "question": "Q1", "text": "Une phrase.", "validated": True},
            {"id": "R2", "page_id": page, "box": [.1,.3,.4,.1], "question": "Q2", "text": "Signe +", "validated": True},
        ]
        patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=regions))
        before = [plan(store, conn, copy_id, source={"kind": "grade", "question": q}) for q in ("Q1", "Q2")]
    url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
    with browser(store) as client:
        client.get("/")
        endpoint, source = document(client, student)
        spelling = measure(client, endpoint, category="spelling").json()
        item = {"measure_id": spelling["id"], "measure_version": 1, "actual": "applied", "criterion_id": "C1"}
        payload = {"version": 0, "status": "confirmed", "variant": "A", "items": [item]}
        draft = client.post(url + "/preview", json=payload).json()
        revised = client.put(endpoint + "/measures/" + spelling["id"], json={
            **{key: value for key, value in spelling.items() if key not in {"id", "author", "created_at"}},
            "version": 1, "source_version": source["version"], "wording": "Libellé vérifié depuis la source.",
        })
        assert revised.status_code == 200, revised.text
        stale = client.post(url + "/confirm", json={**payload, "token": draft["token"]})
        assert stale.status_code == 409
        payload["items"][0]["measure_version"] = 2
        apply_conditions(client, url, payload)
        with store.transaction() as conn:
            assert not still_current(store, conn, copy_id, before[0])
            assert still_current(store, conn, copy_id, before[1])


def test_pap_purge_erases_source_measures_and_applications_and_blocks_old_archive(tmp_path):
    import subprocess
    from contextlib import closing
    import pytest
    from atelier.backup import BackupError, create_backup, restore_backup
    from atelier.copies import set_pages
    from atelier.purge_registry import registry_location
    from atelier.store import Store

    store, copy_id, page, assessment, student = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        all_pages = [row["id"] for row in conn.execute("SELECT id FROM source_page ORDER BY number")]
        set_pages(conn, assessment, copy_id, all_pages)
    archive = tmp_path / "fictive.age"
    key = tmp_path / "identite-fictive.age"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(key)], text=True).strip()
    with browser(store) as client:
        client.get("/")
        endpoint, source = document(client, student)
        confirmed = measure(client, endpoint).json()
        url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
        payload = {"version": 0, "status": "confirmed", "variant": "A", "items": [
            {"measure_id": confirmed["id"], "measure_version": 1, "actual": "applied"},
        ]}
        apply_conditions(client, url, payload)
        before = create_backup(store, recipient, archive)
        rebuilt_path = tmp_path / "restauration-avant"
        assert restore_backup(archive, key, rebuilt_path, registry=registry_location(store.root)) == before
        with closing(Store(rebuilt_path).connect()) as conn:
            assert conn.execute("SELECT original FROM pap_document WHERE reference=?", (source["id"],)).fetchone()[0] == SOURCE_PDF
            assert conn.execute("SELECT count(*) FROM pap_application").fetchone()[0] == 1
        impact = client.get(f"/api/v1/students/{student}/privacy/impact").json()
        assert impact["deletion_available"], impact["blockers"]
        assert impact["counts"]["pap_documents"] == 1
        erased = client.post(f"/api/v1/students/{student}/privacy/purge", json={
            "preview_token": impact["preview_token"], "acknowledge_external": True,
        })
        assert erased.status_code == 200, erased.text
        assert client.get(endpoint + "/pages/1").status_code == 404
        assert upload(client, candidate=str(student)).status_code == 410
        with store.transaction() as conn:
            for table in ("pap_document", "pap_page", "pap_measure", "pap_application"):
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert b"SOURCE-SYNTHETIQUE-PRIVEE" not in store.db.read_bytes()
        with pytest.raises(BackupError):
            restore_backup(archive, key, tmp_path / "refus", registry=registry_location(store.root))


def test_recovery_of_restricted_preparation_cleans_only_its_own_orphans(tmp_path):
    store, copy_id, _, _, _ = fixture(tmp_path)
    orphan = store.tmp / ".pap-processing" / "preparation-fictive"
    orphan.mkdir(parents=True)
    (orphan / "document-prive.pdf").write_bytes(SOURCE_PDF)
    neighbor = store.tmp / "source-independante.txt"
    neighbor.write_text("témoin fictif")
    with browser(store) as client:
        client.get("/")
        assert not orphan.exists()
        assert neighbor.read_text() == "témoin fictif"


def test_group_confirmation_only_completes_previously_established_practical_conditions(tmp_path):
    store, copy_id, page, _, first = fixture(tmp_path)
    with store.transaction(write=True) as conn:
        ordinary = current(conn, copy_id)["assessment"]
        assessment = create_assessment(conn, AssessmentInput(group_id=ordinary["group_id"],
            title="Conditions collectives fictives", date=ordinary["date"], profile=ordinary["profile"]))
        other = conn.execute("SELECT id FROM student WHERE student_id='002'").fetchone()["id"]
    root = f"/api/v1/pap/1/assessments/{assessment['id']}"
    with browser(store) as client:
        client.get("/")
        endpoint, _ = document(client, first)
        time = measure(client, endpoint).json()
        _, saved = apply_conditions(client, root + f"/students/{first}", {
            "version": 0, "status": "confirmed", "variant": "A", "items": [
                {"measure_id": time["id"], "measure_version": 1, "actual": "unknown"},
            ],
        })
        assert saved["version"] == 1 and saved["rules"] == []
        offered = client.get(root + "/practical-group").json()["situations"]
        assert [(item["student_id"], item["eligible"]) for item in offered] == [(first, True), (other, False)]
        selection = {"entries": [{"student_id": first, "version": 1}]}
        preview = client.post(root + "/practical-group/preview", json=selection)
        assert preview.status_code == 200, preview.text
        data = {**selection, "token": preview.json()["token"], "verified_realization": True}
        key = {"Idempotency-Key": "group-pap-fictif"}
        first_result = client.post(root + "/practical-group/confirm", json=data, headers=key)
        assert first_result.status_code == 200, first_result.text
        assert client.post(root + "/practical-group/confirm", json=data, headers=key).json() == first_result.json()
        updated = client.get(root + f"/students/{first}").json()
        assert updated["saved"]["items"][0]["actual"] == "applied"
        assert updated["awaiting_actual"] == []
        assert updated["saved"]["rules"] == []
        assert client.get(root + f"/students/{other}").json()["status"] == "document_not_provided"


def test_revision_preserves_previous_application_and_marks_individual_review(tmp_path):
    store, copy_id, page, assessment, student = fixture(tmp_path)
    url = f"/api/v1/pap/1/assessments/{assessment}/students/{student}"
    with browser(store) as client:
        client.get("/")
        endpoint, source = document(client, student)
        old = measure(client, endpoint).json()
        payload = {"version": 0, "status": "confirmed", "variant": "A", "items": [
            {"measure_id": old["id"], "measure_version": 1, "actual": "unknown"},
        ]}
        _, first = apply_conditions(client, url, payload)
        old_data = client.get(url).json()
        assert old_data["awaiting_actual"] == [old["id"]]
        assert old_data["needs_review"] == []
        assert old_data["saved"]["rules"] == []
        fields = {key: value for key, value in old.items() if key not in {"id", "author", "created_at"}}
        changed = client.put(endpoint + "/measures/" + old["id"], json={
            **fields, "source_version": source["version"], "wording": "Nouvelle formulation vérifiée.",
        })
        assert changed.status_code == 200, changed.text
        reread = client.get(url).json()
        assert reread["needs_review"] == [old["id"]]
        assert reread["saved"] == first
        assert reread["measures"][0]["version"] == 2
        official = measure(client, endpoint, situation="official_exam")
        assert official.status_code == 422
