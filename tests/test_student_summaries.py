import json
from copy import deepcopy

import httpx
import pytest

from atelier.jobs import budget, claim, set_budget
from atelier.store import Store
from atelier.worker import process

from test_providers import providers, response, transport
from test_receipts import browser
from test_syntheses_audit import close_copy, populate_class


RUBRIC = [{"id": "C1", "question": "Q1", "label": "Argument", "max": "1", "skill": "Justifier"}]
SELECTION = {"model": "modele-fictif", "estimate": "0.10"}
PREVIEW_KEYS = ("preview_token", "account_stamp")
OUTPUT = {"sections": [{"text": "Comparer les justifications et reprendre l’étape manquante.",
                        "evidence": [{"observation_id": "O1", "result": "complete"},
                                     {"observation_id": "O2", "result": "partial"}]}]}


def submit(client, path, payload=SELECTION):
    preview = client.post(path + "/preview", json=payload)
    assert preview.status_code == 200, preview.text
    assert preview.json()["maximum_sends"] == 1
    assert preview.json()["budget"]["limit"] == "1"
    confirmed = {**payload, **{key: preview.json()[key] for key in PREVIEW_KEYS}}
    queued = client.post(path, json=confirmed)
    assert queued.status_code == 202, queued.text
    assert client.post(path, json=confirmed).json()["id"] == queued.json()["id"]
    return queued.json()


def advance(store):
    with store.transaction(write=True) as conn:
        job = claim(conn)
    assert job is not None
    process(store, job)


def test_student_summary_preflight_receipt_revision_and_privacy(tmp_path, providers, monkeypatch):
    store, students, assessments = populate_class(tmp_path, [("A", RUBRIC), ("Diagnostic TDAH", RUBRIC), ("A", RUBRIC)])
    providers.configure_provider(store.config, {"api_key": "fictive-summary", "project": "proj_fictif"})
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
    sent = []

    def reply(request):
        body = json.loads(request.content)
        payload = json.loads(body["input"][0]["content"][0]["text"])
        assert set(payload) == {"language", "observations"}
        assert [item["assessment"] for item in payload["observations"]] == ["E1", "E2"]
        assert [item["result"] for item in payload["observations"]] == ["complete", "partial"]
        raw = json.dumps(payload, ensure_ascii=False)
        assert all(s not in raw for s in ("IDENTITE-FICTIVE", "Alice", "Ligne 1", "Évaluation 2", "TDAH"))
        sent.append(payload)
        return httpx.Response(200, json=response(OUTPUT, model=SELECTION["model"]))

    transport(monkeypatch, providers, reply)
    uri = f"/api/v1/students/{students[0]}/summary"
    with browser(store) as client:
        client.get("/")
        for (_, copies), point in zip(assessments[:2], ["1", "0.5"], strict=True):
            close_copy(client, *copies[0], RUBRIC, [point])
        last = assessments[-1][0]
        assert client.put(f"/api/v1/assessments/{last}/roster/{students[0]}",
                          json={"attendance": "absent", "version": 2}).status_code == 200
        assert client.post(uri, json=SELECTION).status_code in {409, 422}
        qpath = "/api/v1/providers/openai/student-summary"
        trial = submit(client, qpath)
        assert not sent
        advance(store)
        assert client.get(f"/api/v1/jobs/{trial['id']}").json()["state"] == "succeeded"
        assert set(client.get("/api/v1/providers").json()["openai"]["qualified"][SELECTION["model"]]) == {"student_summary"}
        assert client.post(qpath + "/preview", json=SELECTION).status_code == 409
        assert client.post(f"/api/v1/students/{students[1]}/summary/preview", json=SELECTION).status_code == 409
        job = submit(client, uri)
        advance(store)
        assert client.get(f"/api/v1/jobs/{job['id']}/receipts").json()["receipts"][0]["attempt"] == 1
        assert len(sent) == 2

    with browser(store) as reopened:
        reopened.get("/")
        report = reopened.get(uri).json()
        assert report["draft"]["state"] == "pending" and report["accepted"] is None
        assert len(report["draft"]["sources"]) == 2
        reviewed = {"job_id": job["id"], "version": 0, "text": "Reprendre le lien entre les deux étapes."}
        accepted = reopened.put(uri, json=reviewed)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["accepted"]["text"] == reviewed["text"]
        export = reopened.get(f"/api/v1/students/{students[0]}/privacy/export").json()
        assert export["student_summary"]["version"] == 1 and export["student_summary"]["state"] == "current"
        assert reopened.put(uri, json=reviewed).status_code == 409
        regen = submit(reopened, uri)
        advance(store)
        state = reopened.get(uri).json()
        assert state["draft"]["job_id"] == regen["id"] and state["accepted"]["text"] == reviewed["text"]
        path = f"/api/v1/copies/{assessments[0][1][0][0]}"
        copy = reopened.get(path).json()["copy"]
        changed = reopened.patch(path, json={"version": copy["version"], "complete": False})
        assert changed.status_code == 200, changed.text
        state = reopened.get(uri).json()
        assert state["draft"]["state"] == "stale" and state["accepted"]["state"] == "stale"
        assert reopened.put(uri, json={**reviewed, "version": 1, "job_id": regen["id"]}).status_code == 409
        assert reopened.get(f"/api/v1/students/{students[0]}/history").json()["evaluations"][0]["grade"] is None


def test_class_anonymous_export_keeps_exclusion_causes_and_versions(tmp_path):
    rubric = [{**RUBRIC[0], "id": "Bob", "question": "Alice", "skill": "Résumer pour Charlie"}]
    store, students, assessments = populate_class(tmp_path, [("Alice", rubric)])
    identifier, copies = assessments[0]
    with browser(store) as client:
        close_copy(client, *copies[0], rubric, ["0.5"])
        assert client.put(f"/api/v1/assessments/{identifier}/roster/{students[2]}",
                          json={"attendance": "absent", "version": 1}).status_code == 200
        detail = client.get(f"/api/v1/assessments/{identifier}/report").json()
        assert detail["exclusions"] == {"absent": 1, "not_finalized": 1}
        export = client.get(f"/api/v1/assessments/{identifier}/report/class-export")
        assert export.status_code == 200 and "attachment" in export.headers["content-disposition"]
        body = export.json()
        assert body["count"] == 1 and body["registered"] == 3 and body["average"] == "10.00"
        assert len(body["questions"]) == 1 and body["skill_matrix"][0]["question"] in body["questions"]
        assert all(s not in export.text for s in ("IDENTITE-FICTIVE", "Alice", "Bob", "Charlie", "copy_id", "snapshot_id"))


@pytest.mark.parametrize("result", ["contradictory", "wrong_id", "missing_evidence"])
def test_invalid_structured_summary_keeps_receipt_without_qualification(tmp_path, providers, monkeypatch, result):
    store = Store(tmp_path)
    store.init()
    providers.configure_provider(store.config, {"api_key": "fictive-summary", "project": "proj_fictif"})
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
    body = deepcopy(OUTPUT)
    evidence = body["sections"][0]["evidence"]
    if result == "contradictory":
        evidence[1]["result"] = "complete"
    elif result == "wrong_id":
        evidence[1]["observation_id"] = "O19"
    else:
        evidence.pop()
    transport(monkeypatch, providers, lambda _: httpx.Response(200, json=response(body, model=SELECTION["model"])))
    with browser(store) as client:
        client.get("/")
        trial = submit(client, "/api/v1/providers/openai/student-summary")
        advance(store)
        receipt = client.get(f"/api/v1/jobs/{trial['id']}/receipts").json()["receipts"][0]
        assert receipt["business_validation"] == "rejetée" and receipt["consumption"]["total_tokens"] == 34
        assert client.get("/api/v1/providers").json()["openai"]["qualified"] == {}
    with store.transaction() as conn:
        assert budget(conn)["used"] == "0.1" and budget(conn)["reserved"] == "0"


def test_different_variants_are_not_compared_in_interview():
    from atelier.reports import interview_details

    shared = {"skill": "Justifier", "date": "2026-11-20", "max": "1", "difficulty": "standard",
              "proof": {"id": "R1"}, "error_kind": "justification"}
    items = [{**shared, "assessment_id": 1, "variant": "A", "points": "1"},
             {**shared, "assessment_id": 2, "variant": "B", "points": "0"},
             {**shared, "assessment_id": 3, "variant": "C", "points": "0"}]
    report = interview_details(items)
    assert report["contrasts"] == [] and report["recurring_gaps"] == []
