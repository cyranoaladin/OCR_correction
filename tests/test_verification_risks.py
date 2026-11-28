import json

import httpx
import pytest

from atelier.assessment_routes import update_rubric
from atelier.copies import CopyPatch, current, patch_copy, record_decision
from atelier.grading import DecisionInput, RubricInput
from atelier.jobs import budget, claim, set_budget
from atelier.store import load, one
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_plan_trial import job as trial_job, prepare as prepare_trial
from test_providers import providers, response, transport
from test_receipts import browser


RISKS = ("unknown_method", "reference_conflict", "insufficient_evidence", "scoring_disagreement", "high_impact_doubt")


def prepared_copy(tmp_path):
    store, identifier, page_id = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        assessment = current(conn, identifier)["assessment"]
        update_rubric(conn, assessment["id"], RubricInput(
            version=assessment["version"], subject=assessment["subject"], reference=assessment["reference"],
            rubric=[*assessment["rubric"], {"id": "C2", "question": "Q1", "max": "1", "label": "Autre critère"}],
        ))
        copy = current(conn, identifier)["copy"]
        copy = patch_copy(conn, identifier, CopyPatch(version=copy["version"], regions=[
            {"id": "R1", "page_id": page_id, "box": [.1, .1, .4, .1], "question": "Q1",
             "text": "x = ±2", "validated": True, "criterion_ids": ["C1"]},
            {"id": "R2", "page_id": page_id, "box": [.1, .3, .4, .1], "question": "Q1",
             "text": "autre calcul", "validated": True, "criterion_ids": ["C2"]},
        ]))["copy"]
        copy = record_decision(conn, identifier, DecisionInput(
            version=copy["version"], criterion_id="C1", points="1", region_id="R1", motive="MOTIF HUMAIN UNIQUE",
        ))["copy"]
    return store, identifier, copy


@pytest.mark.parametrize("reason", RISKS)
def test_local_review_prepares_five_reasons_without_an_account_or_budget(tmp_path, reason):
    store, identifier, copy = prepared_copy(tmp_path)
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        options = client.get(path + "/verification/options")
        assert options.status_code == 200, options.text
        assert options.json()["criteria"][0]["suggestions"] == []
        draft = {"version": copy["version"], "question": "Q1", "criterion_id": "C1", "verification_reason": reason}
        prepared = client.post(path + "/verification/preview", json=draft)
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()["verification"] == {
            "reason": reason, "question": "Q1", "criterion_id": "C1",
            "copy_version": copy["version"], "reference_version": options.json()["reference_version"],
        }
        assert prepared.json()["criteria"] == ["C1"]
        assert prepared.json()["blocker"] is None
        assert client.post(path + "/verification/preview", json={**draft, "version": copy["version"] - 1}).status_code == 409
        assert client.post(path + "/verification/preview", json={**draft, "question": "Q2"}).status_code == 422
        assert client.post(path + "/verification/preview", json={**draft, "verification_reason": "arbitraire"}).status_code == 422
    with store.transaction() as conn:
        assert one(conn, "SELECT count(*) AS n FROM job")["n"] == 0
        assert budget(conn)["limit"] == "0"


def test_significant_doubt_is_local_and_blocks_preview_of_entire_question(tmp_path):
    store, identifier, copy = prepared_copy(tmp_path)
    copy["regions"][1].update(validated=False, issue="Zone à contrôler", impact=3)
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, identifier, CopyPatch(version=copy["version"], regions=copy["regions"]))["copy"]
    path = f"/api/v1/copies/{identifier}"
    with browser(store) as client:
        options = client.get(path + "/verification/options").json()["criteria"]
        assert options[0]["suggestions"] == []
        assert options[1]["suggestions"] == [{"reason": "high_impact_doubt", "region_ids": ["R2"]}]
        draft = {"version": copy["version"], "question": "Q1", "verification_reason": "high_impact_doubt"}
        prepared = client.post(path + "/verification/preview", json=draft)
        assert prepared.status_code == 200
        assert prepared.json()["blocker"]
        assert client.post(path + "/jobs/preview", json={
            **draft, "kind": "verify", "provider": "openai", "model": "fictionnel-01", "estimate": "0.02",
        }).status_code == 409
        eligible = client.post(path + "/verification/preview", json={**draft, "criterion_id": "C1"})
        assert eligible.json()["blocker"] is None
        assert eligible.json()["criteria"] == ["C1"]


def test_targeted_second_analysis_excludes_previous_verdict_and_retains_both(tmp_path, monkeypatch, providers):
    store, identifier, copy = prepared_copy(tmp_path)
    model = "fictionnel-01"
    providers.configure_provider(store.config, {"api_key": "fictive-verification-locale"})
    monkeypatch.setattr("atelier.operations.provider_status", lambda *_: {
        "openai": {"qualified": {model: {"grade": True, "verify": True}}},
    })
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            result = [{"criterion_id": "C1", "points": "2", "region_id": "R1", "quote": "x = ±2",
                       "observation": "VERDICT INITIAL UNIQUE", "contradiction": False},
                      {"criterion_id": "C2", "points": None, "region_id": None, "quote": None,
                       "observation": "Preuve à préciser.", "contradiction": False}]
        else:
            assert len(requests) == 2
            content = body["input"][0]["content"]
            assert len(content) == 1
            context = json.loads(content[0]["text"])
            assert set(context) == {"profile", "subject", "reference", "criteria", "regions", "complete", "applicable_rules"}
            assert [item["id"] for item in context["criteria"]] == ["C1"]
            assert [item["id"] for item in context["regions"]] == ["R1"]
            for marker in ("VERDICT INITIAL UNIQUE", "MOTIF HUMAIN UNIQUE", "scoring_disagreement",
                           "previous_analysis", "proposals"):
                assert marker not in content[0]["text"]
            result = [{"criterion_id": "C1", "points": "0.5", "region_id": "R1", "quote": "x = ±2",
                       "observation": "Seconde lecture de la démarche.", "contradiction": False}]
        return httpx.Response(200, json=response({"proposals": result}))

    transport(monkeypatch, providers, handler)
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
    path = f"/api/v1/copies/{identifier}"
    selection = {"model": model, "provider": "openai", "estimate": "0.02", "question": "Q1"}
    with browser(store) as client:
        first_request = {**selection, "version": copy["version"], "kind": "grade"}
        first_preview = client.post(path + "/jobs/preview", json=first_request)
        assert first_preview.status_code == 200, first_preview.text
        quote = first_preview.json()
        first = client.post(path + "/jobs", json={**first_request, "account_stamp": quote["account"]["stamp"],
                                                 "preview_token": quote["preview_token"]})
        assert first.status_code == 202, first.text
        with store.transaction(write=True) as conn:
            process_id = claim(conn)
        process(store, process_id)
        updated = client.get(path).json()["copy"]
        assert updated["proposals"]["C1"]["points"] == "2"
        opts = client.get(path + "/verification/options").json()["criteria"]
        assert opts[0]["suggestions"] == [{"reason": "scoring_disagreement"}]
        assert opts[1]["suggestions"] == [{"reason": "insufficient_evidence"}]
        payload = {**selection, "version": updated["version"], "kind": "verify",
                   "criterion_id": "C1", "verification_reason": "scoring_disagreement"}
        assert client.post(path + "/jobs", json=payload).status_code == 409
        assert len(requests) == 1
        quoted = client.post(path + "/jobs/preview", json=payload)
        assert quoted.status_code == 200, quoted.text
        preview = quoted.json()
        assert preview["criteria"] == ["C1"]
        assert preview["verification"]["reason"] == "scoring_disagreement"
        send = {**payload, "account_stamp": preview["account"]["stamp"], "preview_token": preview["preview_token"]}
        assert client.post(path + "/jobs", json={**send, "verification_reason": "unknown_method"}).status_code == 409
        second = client.post(path + "/jobs", json=send)
        assert second.status_code == 202, second.text
        assert len(requests) == 1
        second_id = second.json()["id"]
        with store.transaction(write=True) as conn:
            claimed = claim(conn)
            manifest = load(claimed["payload"])
            assert manifest["plan"]["selector"]["verification_reason"] == "scoring_disagreement"
            assert manifest["plan"]["copy_version"] == updated["version"]
        process(store, claimed)
        job = client.get(f"/api/v1/jobs/{second_id}").json()
        assert job["state"] == "awaiting_review", job
        assert job["verification"] == preview["verification"]
        final = client.get(path).json()["copy"]
        assert final["decisions"]["C1"]["points"] == "1"
        assert final["proposals"]["C1"]["points"] == "0.5"
        assert final["proposals"]["C1"]["previous_analysis"]["observation"] == "VERDICT INITIAL UNIQUE"
        assert final["proposals"]["C1"]["previous_analysis"]["job_id"] == first.json()["id"]
        assert final["proposals"]["C2"] == updated["proposals"]["C2"]
    assert len(requests) == 2


def test_prepared_analysis_stays_local_when_the_copy_changes_before_worker(tmp_path, monkeypatch, providers):
    store, identifier, copy = prepared_copy(tmp_path)
    model = "fictionnel-01"
    providers.configure_provider(store.config, {"api_key": "fictive-verification-locale"})
    monkeypatch.setattr("atelier.operations.provider_status", lambda *_: {
        "openai": {"qualified": {model: {"verify": True}}},
    })

    def no_transport(_):
        pytest.fail("Une demande devenue obsolète a atteint le transport.")

    transport(monkeypatch, providers, no_transport)
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
    path = f"/api/v1/copies/{identifier}"
    verify = {"model": model, "provider": "openai", "estimate": "0.02", "question": "Q1",
              "criterion_id": "C1", "version": copy["version"], "kind": "verify",
              "verification_reason": "reference_conflict"}
    with browser(store) as client:
        preview = client.post(path + "/jobs/preview", json=verify).json()
        submitted = client.post(path + "/jobs", json={
            **verify, "account_stamp": preview["account"]["stamp"], "preview_token": preview["preview_token"],
        })
        assert submitted.status_code == 202, submitted.text
        with store.transaction(write=True) as conn:
            claimed = claim(conn)
            record_decision(conn, identifier, DecisionInput(
                version=copy["version"], criterion_id="C1", points="1.25", region_id="R1", motive="Autre arbitrage.",
            ))
        process(store, claimed)
        state = client.get(f"/api/v1/jobs/{submitted.json()['id']}").json()
        assert state["state"] == "failed"
        assert "entrées ont changé" in state["error"]
        with store.transaction() as conn:
            assert budget(conn)["remaining"] == "1"


def test_limited_trial_does_not_authorize_second_analysis(tmp_path, monkeypatch):
    client, store, run, activation, _ = prepare_trial(tmp_path, monkeypatch)
    try:
        plan = "/api/v1/providers/chatgpt/plan-trial"
        assert client.post(plan, json=activation).status_code == 200
        case = run["copies"][0]
        path = f"/api/v1/copies/{case['copy_id']}"
        copy = client.get(path).json()["copy"]
        changed = client.patch(path, json={"version": copy["version"], "regions": [
            {"id": "R1", "page_id": case["page_id"], "box": [.1, .1, .4, .1],
             "question": "Q1", "text": "x = ±2", "validated": True},
        ]})
        assert changed.status_code == 200, changed.text
        verify = {"question": "Q1", "verification_reason": "unknown_method"}
        local = client.post(path + "/verification/preview", json={**verify, "version": changed.json()["copy"]["version"]})
        assert local.status_code == 200, local.text
        assert local.json()["blocker"] is None
        refused = trial_job(client, case, kind="verify", **verify)
        assert refused.status_code == 409
        assert "sort du périmètre" in refused.json()["detail"]
        assert trial_job(client, case, kind="verify", plan_trial=False, **verify).status_code == 409
        state = client.get("/api/v1/providers").json()["chatgpt"]["plan_trial"]
        assert state["remaining"] == 6
        assert state["used"] == 0
        with store.transaction() as conn:
            assert budget(conn)["limit"] == "0"
    finally:
        client.close()
