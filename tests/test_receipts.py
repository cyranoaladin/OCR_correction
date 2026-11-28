import errno

from fastapi.testclient import TestClient

from atelier.api import create_app
from atelier.copies import CopyPatch, current, finalize, patch_copy, record_decision
from atelier.grading import DecisionInput
from atelier.jobs import claim, enqueue, set_budget
from atelier.providers import ProviderError
from atelier.store import one
from atelier.worker import process

from test_assisted_workflow import assigned_copy
from test_workflow import multi_pdf


def browser(store):
    return TestClient(create_app(store.root), base_url="http://127.0.0.1:8765", headers={"X-Atelier": "1"})


def signed_copy(store, copy_id, page):
    with store.transaction(write=True) as conn:
        data = patch_copy(conn, copy_id, CopyPatch(version=1, regions=[{"id": "R1", "page_id": page,
                          "box": [.03,.05,.75,.08], "text": "x = ±2", "question": "Q1", "validated": True}]))["copy"]
        data = record_decision(conn, copy_id, DecisionInput(version=data["version"], criterion_id="C1", points="2",
                               region_id="R1", motive="Démarche admise et visible."))["copy"]
        return finalize(conn, copy_id, data["version"])


def test_ambiguous_python_blocks_execution_but_literal_syntax_error_is_reported(tmp_path):
    store, copy_id, page_id = assigned_copy(tmp_path)
    region = {"id": "R1", "page_id": page_id, "box": [.05,.1,.8,.2], "question": "Q1", "kind": "code",
              "text": "def code():\nreturn 100", "issue": "Inscription 10 ou 100 et indentation incertaine",
              "impact": 4, "validated": False}
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, copy_id, CopyPatch(version=1, regions=[region]))["copy"]
    route = f"/api/v1/copies/{copy_id}/checks/python"
    payload = {"region_id": "R1", "version": copy["version"], "cases": [{"function": "code", "args": [], "expected": 100}]}
    with browser(store) as client:
        assert client.post(route, json=payload).status_code == 409
        region.update(validated=True, issue=None, resolution="L’absence d’indentation est visible sur le document fictif.")
        with store.transaction(write=True) as conn:
            data = patch_copy(conn, copy_id, CopyPatch(version=copy["version"], regions=[region]))["copy"]
        payload["version"] = data["version"]
        job = client.post(route, json=payload)
        assert job.status_code == 202, job.text
        with store.transaction(write=True) as conn:
            candidate = claim(conn)
        process(store, candidate)
        result = client.get(f"/api/v1/jobs/{candidate['id']}").json()["result"]
        assert result["cases"][0]["passed"] is False
        assert "IndentationError" in result["cases"][0]["stderr"]
        assert client.get(f"/api/v1/copies/{copy_id}").json()["copy"]["score"]["grade"] is None


def test_egress_uses_masked_bytes_before_adapter(tmp_path, monkeypatch):
    from atelier.assistance import plan, run_inference
    from PIL import Image, ImageStat
    import io

    store, copy_id, page_id = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        patch_copy(conn, copy_id, CopyPatch(version=1, masks=[{"page_id": page_id, "approved": True,
                  "boxes": [[0, 0, 1, .5]]}]))
        entry = plan(store, conn, copy_id, source={"kind": "read"})
        manifest = {"identity": "fictive", "plan": entry}
        set_budget(conn, "0.20")
        enqueue(conn, "read", copy_id, manifest, "openai", "fictif", "0.10")
        job = claim(conn)
    seen = []

    def capture(_directory, _provider, _model, kind, context, images, **kwargs):
        assert kind == "read" and "student" not in context and "reference" not in context
        assert len(images) == 1
        with Image.open(io.BytesIO(images[0])) as proof:
            assert not proof.getexif() and "comment" not in proof.info
            w, h = proof.size
            values = ImageStat.Stat(proof.crop((0, 0, w, h // 3))).mean
            assert min(values) >= 250 or max(values) <= 10
        seen.extend(images)
        return {"result": {}, "usage": {}}

    monkeypatch.setattr("atelier.assistance.infer", capture)
    result = run_inference(store, job, entry, lambda: True)
    assert seen and result["image_hashes"][0] != entry["images"][0]["digest"]


def test_disk_full_and_permission_failure_preserve_existing_snapshot(tmp_path, monkeypatch):
    store, copy_id, page = assigned_copy(tmp_path)
    snapshot = signed_copy(store, copy_id, page)
    assessment_id = snapshot["assessment"]["id"]

    with browser(store) as client:
        for reason in (errno.ENOSPC, errno.EACCES):
            def reject(*_):
                raise OSError(reason, "échec injecté")
            monkeypatch.setattr("atelier.assessment_routes.store_blob", reject)
            result = client.post(f"/api/v1/assessments/{assessment_id}/upload",
                                 files={"file": ("test.pdf", multi_pdf(), "application/pdf")})
            assert result.status_code == 507, result.text
            current_copy = client.get(f"/api/v1/copies/{copy_id}").json()["copy"]
            assert current_copy["final_id"] == snapshot["id"] and current_copy["score"]["grade"] == "20.00"


def test_quota_pauses_but_rate_limit_retries_and_stream_loss_is_uncertain(tmp_path, monkeypatch):
    store, copy_id, page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        set_budget(conn, "0.6")
        for index in range(3):
            enqueue(conn, "qualify_read", None, {"identity": "fictive", "scenario": index}, "chatgpt", "fictif", "0.1")

    for code in ("rate_limit", "quota", "outcome_unknown"):
        def reject(*_):
            raise ProviderError(code, "Erreur injectée", retry_after=3)
        monkeypatch.setattr("atelier.worker.qualify", reject)
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        with store.transaction() as conn:
            row = one(conn, "SELECT state,retry_at,charged,provider FROM job WHERE id=?", (job["id"],))
            assert row["provider"] == "chatgpt"
            if code == "rate_limit":
                assert row["state"] == "queued" and row["retry_at"] > 0 and row["charged"] == 0
            elif code == "quota":
                assert row["state"] == "paused" and row["charged"] == 0
            else:
                assert row["state"] == "outcome_unknown" and row["charged"] == 100000


def test_image_variant_is_job_persisted_without_overwriting_canonical_page(tmp_path):
    store, copy_id, page = assigned_copy(tmp_path)
    with browser(store) as client:
        original = client.get(f"/api/v1/pages/{page}/image").content
        recipe = client.post(f"/api/v1/pages/{page}/variants", json={"rotation": 90,"deskew": 5,"contrast": 1.2,
                                                                    "crop":[.02,.02,.8,.7]})
        assert recipe.status_code == 202
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        parsed = client.get(f"/api/v1/pages/{page}/variants").json()
        assert len(parsed) == 1 and parsed[0]["parameters"]["rotation"] == 90
        assert len(parsed[0]["geometry"]["transform"]) == 3
        result = client.get(f"/api/v1/pages/{page}/variants/{parsed[0]['id']}/image")
        assert result.status_code == 200 and result.content != original
        assert client.get(f"/api/v1/pages/{page}/image").content == original


def test_separate_reassignment_retires_named_snapshot_without_retranscribing(tmp_path):
    from atelier.store import dump
    store, copy_id, page = assigned_copy(tmp_path)
    old = signed_copy(store, copy_id, page)
    aid = old["assessment"]["id"]
    original = old["student"]["id"]
    with store.transaction(write=True) as conn:
        second = one(conn, """INSERT INTO student(workspace_id,student_id,nom,prenom)
            VALUES (1, '002', 'Homonyme', 'Camille') RETURNING id,student_id,nom,prenom""")
        conn.execute("INSERT INTO roster(assessment_id,student_id,identity) VALUES (?,?,?)",
                     (aid, second["id"], dump(second)))
        current_copy = current(conn, copy_id)["copy"]
        result = patch_copy(conn, copy_id, CopyPatch(version=current_copy["version"], student_id=second["id"]))
        assert result["student"]["student_id"] == "002"
        assert result["copy"]["regions"] == current_copy["regions"]
        assert not result["copy"]["finalized"]
        assert one(conn, "SELECT attendance FROM roster WHERE assessment_id=? AND student_id=?", (aid, original))["attendance"] == "not_imported"
        assert len(result["snapshots"]) == 1


def test_empty_list_is_reported_separately_from_ordinary_case():
    from atelier.sandbox import run_python
    result = run_python("def premier(values):\n    return values[0]\n", [
        {"function": "premier", "args": [[5, 6]], "expected": 5},
        {"function": "premier", "args": [[]], "expected": None}])
    assert result["status"] == "completed"
    assert [case["passed"] for case in result["cases"]] == [True, False]
    assert "IndexError" in result["cases"][1]["stderr"]
    assert "points" not in result


def test_student_history_keeps_absence_and_unobserved_skills_separate(tmp_path):
    from atelier.assessment_routes import AssessmentInput, create_assessment
    store, copy_id, page = assigned_copy(tmp_path)
    snapshot = signed_copy(store, copy_id, page)
    student = snapshot["student"]["id"]
    with store.transaction(write=True) as conn:
        for title, attendance in [("Notion non observée", "not_imported"), ("Absent au devoir", "absent")]:
            candidate = create_assessment(conn, AssessmentInput(group_id=snapshot["assessment"]["group_id"],
                title=title, date="2026-11-21", profile="Première EDS mathématiques"))
            conn.execute("UPDATE roster SET attendance=? WHERE assessment_id=? AND student_id=?",
                         (attendance, candidate["id"], student))
    with browser(store) as client:
        result = client.get(f"/api/v1/students/{student}/history").json()
        assert len(result["evaluations"]) == 3
        records = {record["attendance"]: record["grade"] for record in result["evaluations"]}
        assert records == {"present": "20.00", "absent": None, "not_imported": None}
        assert len(result["observations"]) == 1
def test_default_provider_model_change_is_versioned_and_leaves_existing_jobs(tmp_path):
    from atelier.jobs import enqueue
    from atelier.store import Store

    store = Store(tmp_path / "atelier")
    store.init()
    with store.transaction(write=True) as conn:
        job = enqueue(conn, "read_local", None, {"fixture": True}, model="ancien")
    with browser(store) as client:
        endpoint = "/api/v1/providers"
        before = client.get(endpoint).json()
        assert before["openai"]["default_model"] == {"model": None, "version": 1}
        result = client.put(endpoint + "/openai/default-model", json={"version": 1, "model": "nouveau"})
        assert result.status_code == 200, result.text
        assert client.put(endpoint + "/openai/default-model", json={"version": 1, "model": "autre"}).status_code == 409
        after = client.get(endpoint).json()
        assert after["openai"]["default_model"] == {"model": "nouveau", "version": 2}
        assert before["budget"] == after["budget"]
        assert before["chatgpt"]["plan_trial"] == after["chatgpt"]["plan_trial"]
        assert client.get(f"/api/v1/jobs/{job['id']}").json()["model"] == "ancien"
