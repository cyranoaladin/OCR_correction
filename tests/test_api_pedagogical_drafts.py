import csv
import io
import json
import subprocess

import httpx
import pytest

from atelier.assistance import plan
from atelier.copies import CopyPatch, current, patch_copy, record_decision
from atelier.grading import DecisionInput
from atelier.jobs import claim, enqueue, set_budget
from atelier.worker import process

from test_assisted_workflow import assigned_copy
from test_providers import providers, response, transport
from test_receipts import browser


def prepared_job(tmp_path, providers):
    store, identifier, page = assigned_copy(tmp_path)
    providers.configure_provider(store.config, {"api_key": "fictive-drafts", "project": "proj_fictif"})
    identity = providers.provider_identity(store.config, "openai")
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, identifier, CopyPatch(version=1, regions=[
            {"id": "R1", "page_id": page, "box": [.1, .1, .4, .1], "question": "Q1",
             "text": "x² = 4 donc x = 2. Camille", "validated": True}
        ], feedback="Appréciation d’origine.")).get("copy")
        copy = record_decision(conn, identifier, DecisionInput(version=copy["version"], criterion_id="C1",
                               region_id="R1", points="1", motive="Une seule solution est donnée."))["copy"]
        copy["proposals"]["C1"] = {"points": "2"}
        from atelier.copies import persist
        persist(conn, copy, "proposition divergente", invalidate_snapshot=False)
        context = plan(store, conn, identifier, source={"kind": "feedback"})
        set_budget(conn, "1")
        job = enqueue(conn, "feedback", identifier, {"identity": identity, "plan": context, "single_send": True},
                      "openai", "fictionnel-01", "0.10")
        claimed = claim(conn)
    evidence = {"criterion_id": "C1", "question": "Q1", "region_id": "R1", "quote": "x = 2"}
    output = {
        "copy_id": str(identifier),
        "annotations": [{**evidence, "text": "Donne aussi la seconde solution."}],
        "appreciation": {"text": "Le carré est isolé. Donne aussi la seconde solution.", "evidence": [evidence]},
        "summary": {"text": "Une solution est visible, la seconde manque.", "evidence": [evidence]},
    }
    return store, identifier, claimed, output


def test_worker_persists_drafts_and_teacher_applies_them_to_one_snapshot(tmp_path, providers, monkeypatch):
    store, identifier, job, output = prepared_job(tmp_path, providers)
    sent = []

    def reply(request):
        sent.append(str(request.url))
        envelope = json.loads(request.content)
        content, = envelope["input"][0]["content"]
        payload = json.loads(content["text"])
        assert set(payload) == {"copy_id", "language", "observations"}
        assert payload["observations"][0]["points"] == "1"
        assert "Camille" not in content["text"]
        assert envelope["text"]["format"]["strict"] is True
        return httpx.Response(200, json=response(output))

    transport(monkeypatch, providers, reply)
    process(store, job)
    assert sent == ["https://api.openai.com/v1/responses"]
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as restarted:
        body = restarted.get(path).json()
        copy = body["copy"]
        assert copy["feedback"] == "Appréciation d’origine."
        assert copy["decisions"]["C1"]["points"] == "1"
        assert copy["proposals"]["C1"]["points"] == "2"
        assert not copy["annotations"] and not copy["finalized"]

        draft = restarted.get(path + "/feedback/api").json()
        assert draft["draft"]["content"] == output
        assert draft["draft"]["state"] == "pending"

        edit = {"version": draft["version"], "job_id": job["id"], "action": "accept",
                "annotations": [{"index": 0, "text": output["annotations"][0]["text"]}],
                "appreciation": "Reprends la conclusion en donnant deux solutions.",
                "summary": output["summary"]["text"]}
        blocked = restarted.post(path + "/feedback/api", json=edit)
        assert blocked.status_code == 409, blocked.text
        accepted = restarted.post(path + "/feedback/api", json={**edit, "replace_appreciation": True})
        assert accepted.status_code == 200, accepted.text
        reviewed = accepted.json()["copy"]
        assert reviewed["feedback_origin"]["kind"] == "human"
        assert reviewed["summary_origin"]["kind"] == "api"
        assert reviewed["annotation_origins"][reviewed["annotations"][0]["id"]]["job_id"] == job["id"]
        assert reviewed["decisions"] == copy["decisions"]
        assert restarted.get(path + "/feedback/api").json()["draft"]["state"] == "accepted"
        snapshot = restarted.post(path + "/finalize", json={"version": reviewed["version"]}).json()
        assert snapshot["score"]["grade"] == "10.00"
        assert snapshot["copy"]["copy_summary"] == output["summary"]["text"]
        target = restarted.get(f"/api/v1/assessments/{copy['assessment_id']}/export")
        row, = csv.DictReader(io.StringIO(target.content.decode("utf-8-sig")), delimiter=";")
        assert row["instantane"] == str(snapshot["id"])
        assert row["appreciation"] == reviewed["feedback"]
        assert row["bilan_de_copie"] == reviewed["copy_summary"]
        pdf = restarted.get(path + "/export", params={"snapshot": snapshot["id"]})
        contents = subprocess.run(["pdftotext", "-", "-"], input=pdf.content, check=True,
                                  stdout=subprocess.PIPE).stdout.decode()
        assert "Instantané " + str(snapshot["id"]) in contents
        assert reviewed["copy_summary"] in contents
        assert reviewed["annotations"][0]["text"] in contents
        from atelier.privacy import student_export
        with store.transaction() as conn:
            individual, = student_export(conn, copy["student_id"])["copies"]
        assert individual["copy"]["copy_summary"] == reviewed["copy_summary"]


@pytest.mark.parametrize("mode", ["reference", "motivation", "stale", "refusal", "incomplete"])
def test_invalid_or_outdated_drafts_never_replace_existing_texts(tmp_path, providers, monkeypatch, mode):
    store, identifier, job, output = prepared_job(tmp_path, providers)

    def reply(_request):
        if mode == "reference":
            output["annotations"][0]["region_id"] = "ailleurs"
        if mode == "motivation":
            output["annotations"][0]["text"] = "L’élève n’a fourni aucun effort."
        if mode == "stale":
            with store.transaction(write=True) as conn:
                copy = current(conn, identifier)["copy"]
                record_decision(conn, identifier, DecisionInput(version=copy["version"], criterion_id="C1",
                                region_id="R1", points="1.5", motive="Différence de jugement."))
        extra = {}
        if mode == "refusal":
            extra["output"] = [{"type": "message", "content": [{"type": "refusal", "refusal": "fictif"}]}]
        if mode == "incomplete":
            extra["status"] = "incomplete"
        return httpx.Response(200, json=response(output, **extra))

    transport(monkeypatch, providers, reply)
    process(store, job)
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        body = client.get(path).json()["copy"]
        assert body["feedback"] == "Appréciation d’origine."
        assert client.get(path + "/feedback/api").json()["draft"] is None
        record = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert record["state"] != "awaiting_review"
        assert record["usage"]["total_tokens"] == 34


def test_local_appraisal_source_is_verified(tmp_path):
    store, identifier, page = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, identifier, CopyPatch(version=1, regions=[
            {"id": "R1", "page_id": page, "box": [.1, .1, .4, .1], "question": "Q1",
             "text": "x = 2", "validated": True}
        ]))["copy"]
        copy = record_decision(conn, identifier, DecisionInput(version=copy["version"], criterion_id="C1",
                               points="1", region_id="R1", motive="Il manque la seconde solution."))["copy"]
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        proposed = client.get(path + "/feedback/draft").json()["draft"]
        params = {"version": copy["version"], "feedback_source": "local", "feedback": proposed}
        assert client.patch(path, json={**params, "feedback": "Texte différent."}).status_code == 422
        saved = client.patch(path, json=params).json()["copy"]
        assert saved["feedback_origin"] == {"kind": "local"}
        modified = client.patch(path, json={"version": saved["version"], "feedback": "Texte différent."})
        assert modified.json()["copy"]["feedback_origin"] == {"kind": "human"}
