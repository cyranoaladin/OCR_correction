import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from atelier import operations, plan_trial, providers
from atelier.api import create_app
from atelier import qualification_cli as cli
from atelier.jobs import claim, enqueue, recover, transition
from atelier.store import load
from atelier.worker import process
from test_providers import response, transport


def prepare(tmp_path, monkeypatch):
    store = create_app(tmp_path / "data").state.store

    def next_job():
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)

    monkeypatch.setattr(cli, "wait_import", lambda *_: next_job())
    monkeypatch.setattr(operations, "provider_identity", lambda *_: "bound-account")
    monkeypatch.setattr(operations, "provider_models", lambda *_: ["vision-test"])
    monkeypatch.setattr(providers.provider_siwc, "access_credentials", lambda *_: ("dummy-oauth", "bound-account"))
    client = TestClient(create_app(store.root), base_url="http://127.0.0.1:8765", headers={"X-Atelier": "1"})
    run = cli.prepare(client, tmp_path / "trial")
    ids = {case["kind"]: case["copy_id"] for case in run["copies"]}
    for case in run["copies"]:
        path = f"/api/v1/copies/{case['copy_id']}"
        data = client.patch(path, json={"version":case["initial_copy_version"],
            "masks":[{"page_id":case["page_id"], "approved":True, "boxes":[]} ]})
        assert data.status_code == 200
    activation = {"model":"vision-test", "account_id":"bound-account", "copies":ids, "plan_only_confirmed":True}
    return client, store, run, activation, next_job


def job(client, case, kind="read", provider="chatgpt", **extra):
    path = f"/api/v1/copies/{case['copy_id']}"
    version = client.get(path).json()["copy"]["version"]
    return client.post(path + "/jobs", json={"version":version, "kind":kind, "provider":provider,
        "model":"vision-test", "estimate":"0", "plan_trial":True, **extra})


def test_trial_is_explicit_bound_and_no_fallback(tmp_path, monkeypatch):
    client, store, run, activation, next_job = prepare(tmp_path, monkeypatch)
    plan = "/api/v1/providers/chatgpt/plan-trial"
    try:
        with store.transaction(write=True) as conn:
            assert conn.execute("SELECT value FROM settings WHERE key='budget'").fetchone()["value"] == "0"
            legacy = enqueue(conn, "grade", None, {}, provider=None)
            transition(conn, legacy["id"], "failed")
            conn.execute("UPDATE job SET provider='openai', model='old', estimate=10000 WHERE id=?", (legacy["id"],))
        assert client.post(plan, json={**activation,"plan_only_confirmed":False}).status_code == 422
        generic_trial = {"provider": "chatgpt", "model": "vision-test", "estimate": "0.01"}
        before_plan = client.post("/api/v1/providers/qualify", json=generic_trial)
        assert before_plan.status_code == 409
        assert "Budget local insuffisant" in before_plan.json()["detail"]
        wrong = {"math":run["copies"][1]["copy_id"], "python":run["copies"][0]["copy_id"]}
        assert client.post(plan, json={**activation,"copies":wrong}).status_code == 409
        result = client.post(plan, json=activation)
        assert result.status_code == 200, result.text
        assert result.json()["remaining"] == 6
        assert client.post(plan, json=activation).status_code == 409
        case = run["copies"][0]
        assert job(client, case, "grade").status_code == 409
        assert job(client, case, provider="openai").status_code == 409
        assert job(client, case, estimate="0.01").status_code == 409
        budget_version = client.get("/api/v1/providers").json()["budget"]["version"]
        assert client.put("/api/v1/budget", json={"limit":"1", "version": budget_version}).status_code == 409
        during_plan = client.post("/api/v1/providers/qualify", json=generic_trial)
        assert during_plan.status_code == 409
        assert "lecture des deux copies imprimées" in during_plan.json()["detail"]
        assert client.post(f"/api/v1/jobs/{legacy['id']}/control", json={"action":"retry"}).status_code == 409
        assert client.post(f"/api/v1/assessments/{case['assessment_id']}/jobs", json={
            "provider":"chatgpt", "model":"vision-test", "estimate":"0",
            "kind":"read", "entries":[{"copy_id":case["copy_id"],"version":2}],
        }).status_code == 409
        assert job(client, case, plan_trial=False).status_code == 409
    finally:
        client.close()


def test_exactly_six_send_permissions_survive_restart_and_error(tmp_path, monkeypatch):
    client, store, run, activation, next_job = prepare(tmp_path, monkeypatch)
    case = run["copies"][0]
    attempted = []
    with store.transaction(write=True) as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES ('privacy.aggregate_micros','10000')")

    def simulate(request):
        attempted.append(request)
        assert request.headers["authorization"] == "Bearer dummy-oauth"
        assert request.url == "https://api.openai.com/v1/responses"
        body = json.loads(request.content)
        assert body["stream"] and body["store"] is False
        assert set(json.loads(body["input"][0]["content"][0]["text"])) == cli.READ_FIELDS
        return httpx.Response(429, json={"error":{"code":"rate_limit_exceeded"}})

    transport(monkeypatch, providers, simulate)
    assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200
    for index in range(6):
        queued = job(client, case)
        assert queued.status_code == 202, queued.text
        identifier = queued.json()["id"]
        assert job(client, case).json()["id"] == identifier
        next_job()
        outcome = client.get(f"/api/v1/jobs/{identifier}").json()
        assert outcome["state"] == "failed" and outcome["attempt"] == 1
        assert len(attempted) == index + 1
    client.close()
    with TestClient(create_app(store.root), base_url="http://127.0.0.1:8765", headers={"X-Atelier": "1"}) as again:
        assert job(again, case).status_code == 409
        status = again.get("/api/v1/providers").json()
        assert status["budget"]["limit"] == "0"
        assert status["budget"]["used"] == "0.01"
        assert status["chatgpt"]["plan_trial"]["used"] == 6
        assert status["chatgpt"]["plan_trial"]["remaining"] == 0
        assert not status["chatgpt"]["plan_trial"]["first_inference_succeeded"]
    assert len(attempted) == 6


def test_interrupted_attempt_remains_in_count_and_receipt(tmp_path, monkeypatch):
    client, store, run, activation, _ = prepare(tmp_path, monkeypatch)
    assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200
    case = run["copies"][0]
    identifier = job(client, case).json()["id"]
    with store.transaction(write=True) as conn:
        active = claim(conn)
        assert active["id"] == identifier
        plan_trial.consume(conn, active, load(active["payload"]), store.blobs)
        conn.execute("UPDATE job SET sent=1 WHERE id=?", (identifier,))
    with store.transaction(write=True) as conn:
        recover(conn, all_running=True)
        assert claim(conn) is None
    status = client.get("/api/v1/providers").json()["chatgpt"]["plan_trial"]
    receipt = client.get(f"/api/v1/jobs/{identifier}/receipts").json()["receipts"][0]
    assert status["used"] == 1 and status["remaining"] == 5
    assert receipt["status"] == "outcome_unknown"
    assert receipt["plan_trial_attempt"] == 1 and receipt["consumption"] is None
    client.close()


def test_partial_response_is_private_and_bound_to_its_receipt(tmp_path, monkeypatch):
    client, store, run, activation, next_job = prepare(tmp_path, monkeypatch)
    with client:
        stream = [
            {"type": "response.created", "response": {"id": "resp_partiel", "model": "vision-test", "status": "in_progress"}},
            {"type": "response.output_text.delta", "delta": 'jeton fictif de sortie incomplète'},
        ]
        transport(monkeypatch, providers, lambda _: httpx.Response(
            200, text="".join(f"data: {json.dumps(event)}\n\n" for event in stream),
            headers={"x-request-id": "req_partielle"},
        ))
        assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200
        identifier = job(client, run["copies"][0]).json()["id"]
        next_job()
        path = f"/api/v1/jobs/{identifier}"
        public = client.get(path).json()
        assert public["state"] == "outcome_unknown" and public["attempt"] == 1
        assert {"raw_output", "manifest"}.isdisjoint(public["result"])
        receipt = client.get(path + "/receipts").json()["receipts"][0]
        assert receipt["response_id"] == "resp_partiel" and receipt["request_id"] == "req_partielle"
        assert receipt["plan_trial_attempt"] == 1 and not receipt["consumption"]
        assert "jeton fictif" not in json.dumps(receipt)
        with store.transaction() as conn:
            protected = load(conn.execute("SELECT result FROM job WHERE id=?", (identifier,)).fetchone()["result"])
        assert protected["raw_output"] == "jeton fictif de sortie incomplète"
        assert protected["manifest"]["plan_trial"]
        assert len(protected["request_sha256"]) == len(protected["image_hashes"][0]) == 64
        assert "dummy-oauth" not in json.dumps(protected)


def test_unauthorized_credentials_do_not_consume_before_transport(tmp_path, monkeypatch):
    client, store, run, activation, next_job = prepare(tmp_path, monkeypatch)
    assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200
    case = run["copies"][0]
    queued = job(client, case).json()
    monkeypatch.setattr(providers.provider_siwc, "access_credentials", lambda *_: ("other-secret", "other-user"))

    def unwanted(*_):
        raise AssertionError("Aucun envoi après changement de compte.")

    transport(monkeypatch, providers, unwanted)
    next_job()
    receipt = client.get(f"/api/v1/jobs/{queued['id']}/receipts").json()["receipts"][0]
    assert receipt["status"] == "auth"
    assert receipt["plan_trial_attempt"] is None
    assert client.get("/api/v1/providers").json()["chatgpt"]["plan_trial"]["used"] == 0
    client.close()


def test_four_attempts_keep_review_gate_and_integrated_receipts(tmp_path, monkeypatch):
    client, store, run, activation, next_job = prepare(tmp_path, monkeypatch)
    assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200

    def simulate(request):
        content = json.loads(request.content)["input"][0]["content"]
        payload = json.loads(content[0]["text"])
        case = next(case for case in run["copies"] if cli.CASES[case["kind"]]["profile"] == payload["profile"])
        fixture = cli.CASES[case["kind"]]
        if len(content) > 1:
            assert set(payload) == cli.READ_FIELDS
            result = {"regions": [{"page_id":str(case["page_id"]), "box":[.02,.02,.8,.8],
                "kind":"formula" if case["kind"]=="math" else "code", "text":fixture["literal"], "presentation":None,
                "question":"Q1", "issue":None, "impact":0, "alternatives":[], "crossed_out":False,
                "margin":False, "continued":False}]}
        else:
            assert payload["reference"] == fixture["reference"]
            assert payload["regions"][0]["text"] == fixture["literal"]
            result = {"proposals":[{"criterion_id":identifier,"points":"1","region_id":payload["regions"][0]["id"],
                                   "quote":fixture["literal"].splitlines()[-1], "observation":"Réponse constatée.",
                                   "contradiction":False} for identifier in fixture["expected_points"]]}
        event = {"type":"response.completed", "response":response(result)}
        return httpx.Response(200,text=f"data: {json.dumps(event)}\n\n",
                              headers={"X-Request-ID":"req-fictive-trial"})

    transport(monkeypatch, providers, simulate)
    for offset, case in enumerate(run["copies"]):
        base = f"/api/v1/copies/{case['copy_id']}"
        read = job(client, case)
        assert read.status_code == 202, read.text
        next_job()
        assert job(client, case, "grade").status_code == 409
        read_state = client.get(base).json()["copy"]
        validation = client.patch(base,json={"version":read_state["version"],
                     "regions":[{**region,"validated":True} for region in read_state["regions"]]})
        assert validation.status_code == 200, validation.text
        grade = job(client, case, "grade")
        assert grade.status_code == 202, grade.text
        next_job()
        detail = client.get(f"/api/v1/jobs/{grade.json()['id']}").json()
        assert detail["state"] == "awaiting_review", detail
        receipt = client.get(f"/api/v1/jobs/{detail['id']}/receipts").json()["receipts"][0]
        assert receipt["plan_trial_attempt"] == 2*(offset+1)
        assert receipt["status"] == "completed" and receipt["business_validation"] == "validée"
        assert receipt["consumption"]["total_tokens"] == 34
        assert receipt["account_balance"] is None and receipt["billed_cost"] is None
    status = client.get("/api/v1/providers").json()["chatgpt"]["plan_trial"]
    assert status["first_inference_succeeded"]
    assert status["used"] == 4 and status["remaining"] == 2
    client.close()


@pytest.mark.parametrize("variant", ["recorded", "absent", "empty", "invalid", "discordant"])
def test_recorded_math_reading_can_be_graded_without_editing_presentation(tmp_path, monkeypatch, variant):
    fixture_path = Path(__file__).parent / "fixtures/relecture-maths-fictive.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    client, _, run, activation, next_job = prepare(tmp_path, monkeypatch)
    case = next(copy for copy in run["copies"] if copy["kind"] == "math")
    base = f"/api/v1/copies/{case['copy_id']}"
    assert client.post("/api/v1/providers/chatgpt/plan-trial", json=activation).status_code == 200
    received = fixture["read"]["regions"][0]
    presentation = {"recorded": received["presentation"], "absent": None, "empty": "",
                    "invalid": r"\frac{", "discordant": "x=500"}[variant]

    def simulate(request):
        content = json.loads(request.content)["input"][0]["content"]
        payload = json.loads(content[0]["text"])
        if len(content) > 1:
            assert set(payload) == cli.READ_FIELDS
            result = {"regions": [{**received, "page_id": str(case["page_id"]), "presentation": presentation}]}
        else:
            region, = payload["regions"]
            assert region["text"] == received["text"]
            assert "presentation" not in region
            result = {"proposals": [{**item, "region_id": region["id"]}
                                    for item in fixture["grade"]["proposals"]]}
        return httpx.Response(200, text=f'data: {json.dumps({"type": "response.completed", "response": response(result)})}\n\n')

    with client:
        transport(monkeypatch, providers, simulate)
        assert job(client, case).status_code == 202
        next_job()
        copy = client.get(base).json()["copy"]
        region, = copy["regions"]
        assert region["presentation"] == (presentation or "")
        assert job(client, case, "grade").status_code == 409
        checked = client.patch(base, json={"version": copy["version"], "regions": [{**region, "validated": True}]})
        assert checked.status_code == 200, checked.text
        correction = job(client, case, "grade")
        assert correction.status_code == 202, correction.text
        next_job()
        copy = client.get(base).json()["copy"]
        assert copy["regions"] == checked.json()["copy"]["regions"]
        assert {key: item["points"] for key, item in copy["proposals"].items()} == {"M1": "1", "M2": "1"}
        trial = client.get("/api/v1/providers").json()["chatgpt"]["plan_trial"]
        assert (trial["used"], trial["reserved"], trial["remaining"]) == (2, 0, 4)
