import json

import httpx
import pytest

from atelier import operations, plan_trial
from atelier.qualification_fixtures import CASES
from test_plan_trial import prepare
from test_providers import providers, reading, response, transport

ENDPOINT = "/api/v1/providers/openai/qualification"


def test_qualification_previews_identify_exact_supports_references_and_reviews(tmp_path, monkeypatch, providers):
    from atelier.api_qualification_fixtures import fixture_manifest
    from atelier.store import Store
    from test_receipts import browser

    store = Store(tmp_path)
    store.init()
    providers.configure_provider(store.config, {"api_key": "fictive-prevol", "project": "proj_fictif"})
    calls = []
    transport(monkeypatch, providers, lambda request: calls.append(request))
    with browser(store) as client:
        client.get("/api/v1/health")
        payload = {"model": "modele-fictif", "ceiling": "5", "allowance": "1"}
        plain = client.post(ENDPOINT + "/preview", json=payload)
        json_rubric = client.post(ENDPOINT + "/preview", json={**payload, "campaign": "structured"})
        assert plain.status_code == json_rubric.status_code == 200, (plain.text, json_rubric.text)
        core, structured = plain.json(), json_rubric.json()

        assert (core["campaign"], core["nominal_operations"], core["max_sends"]) == ("core", 5, 5)
        assert (structured["campaign"], structured["nominal_operations"], structured["max_sends"]) == ("structured", 2, 2)
        assert core["reserve"] == structured["reserve"] == "1"
        assert core["account"] == structured["account"] == "Projet proj_fictif"
        assert structured["model"] == "modele-fictif"
        read, grade, _, _, drafts = core["operations"]
        assert read["case"]["support"]["sha256"] == fixture_manifest("math", "read")["image_sha256"]
        from hashlib import sha256

        image_path = ENDPOINT + f"/support/math/{read['case']['support']['sha256']}"
        image = client.get(image_path)
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
        assert sha256(image.content).hexdigest() == read["case"]["support"]["sha256"]
        assert client.get(ENDPOINT + "/support/math/" + "0" * 64).status_code == 404
        assert read["case"]["references"] == []
        assert grade["dependency"] == "read:math" and grade["case"]["review"]["before"]
        assert drafts["case"]["support"]["id"] == "api-fictive-python-partial"
        assert {step["kind"] for step in structured["operations"]} == {"grade", "verify"}
        for step in structured["operations"]:
            detail = step["case"]
            assert step["maximum_images"] == 0 and step["reserve"] == "0.5"
            assert detail["support"]["id"] == "api-fictive-bareme-json"
            assert detail["support"]["text"].endswith("x = 3")
            assert detail["reference_version"] == 1 and detail["schema_version"] == "1.0-json"
            assert detail["references"][0]["text"] == "Résoudre x² − 9 = 0 dans ℝ."
            assert detail["references"][1]["text"] == "On obtient x² = 9, puis x = −3 ou x = 3."
            assert detail["schema_sha256"] == fixture_manifest(step["fixture"], step["kind"])["schema_sha256"]
            assert detail["review"]["before"] and detail["review"]["after"]
            assert [(item["criterion_id"], item["points"]) for item in detail["expected"]] == [("V1", "1"), ("V2", "0.5")]
        assert not calls
        assert client.get("/api/v1/jobs").json() == []
        assert client.get("/api/v1/providers").json()["budget"]["limit"] == "0"


def test_openai_requires_the_explicit_campaign_even_without_historical_chatgpt(tmp_path, monkeypatch):
    from test_assisted_workflow import assigned_copy
    from test_receipts import browser
    from atelier.jobs import set_budget

    store, _, _ = assigned_copy(tmp_path)
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
    monkeypatch.setattr(operations, "connected_identity", lambda *_: "fictif")
    with browser(store) as client:
        response = client.post("/api/v1/providers/qualify", json={
            "provider": "openai", "model": "vision-test", "estimate": "0.10"})
        assert response.status_code == 409
        assert client.get("/api/v1/jobs").json() == []


def test_reuse_does_not_deadlock_an_alias_that_changed_model_snapshot(tmp_path):
    from atelier.api_qualification import reviewed_fixtures
    from atelier.api_qualification_fixtures import fixture_manifest
    from atelier.jobs import enqueue, set_budget, transition
    from atelier.store import Store

    store = Store(tmp_path)
    store.init()
    manifests = {("read", fixture): fixture_manifest(fixture, "read") for fixture in ("math", "python")}
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
        identifiers = {}
        for index, ((kind, fixture), manifest) in enumerate(manifests.items(), start=1):
            entry = {"identity": "fictif", "api_qualification_run": "simule", "kind": kind,
                     "fixture": fixture, "fixture_manifest": manifest}
            job = enqueue(conn, "qualify_read", None, entry, "openai", "alias-fictif", "0.01")
            identifiers[fixture] = job["id"]
            transition(conn, job["id"], "succeeded", result={"pedagogical_validated": True, "model": f"version-{index}"})
        assert reviewed_fixtures(conn, "fictif", "alias-fictif", manifests) == {("read", "python"): identifiers["python"]}
        assert conn.execute("SELECT count(*) FROM job WHERE state='succeeded'").fetchone()[0] == 2


@pytest.mark.parametrize("historic_count", [None, 4, 6])
def test_api_campaign_independent_of_historical_trial_and_budget(tmp_path, monkeypatch, providers, historic_count):
    client, store, history, authorization, next_job = prepare(tmp_path, monkeypatch)
    sent = []
    try:
        if historic_count is not None:
            assert client.post("/api/v1/providers/chatgpt/plan-trial", json=authorization).status_code == 200
            with store.transaction(write=True) as conn:
                trial = plan_trial.configuration(conn)
                trial["used"] = historic_count
                from atelier.store import dump
                conn.execute("UPDATE settings SET value=? WHERE key=?", (dump(trial), plan_trial.KEY))
        origin_copies = {
            case["copy_id"]: client.get(f"/api/v1/copies/{case['copy_id']}").json() for case in history["copies"]
        }
        monkeypatch.setattr(operations, "provider_identity", lambda path, kind: (
            providers.provider_identity(path, kind) if kind == "openai" else "bound-account"))
        configured = client.put("/api/v1/providers", json={"provider": "openai", "api_key": "cle-fictive-pas-un-secret",
                                                            "project":"proj_fictif"})
        assert configured.status_code == 200
        assert client.get("/api/v1/providers").json()["budget"]["limit"] == "0"
        client.get("/api/v1/health")
        payload = {"model": "vision-test", "ceiling": "5", "allowance": "0.40"}
        quote_response = client.post(ENDPOINT + "/preview", json=payload)
        assert quote_response.status_code == 200, quote_response.text
        quote = quote_response.json()
        assert quote["max_sends"] == 5 and quote["reserve"] == "0.4"
        assert [(item["kind"], item["fixture"]) for item in quote["operations"]] == [
            ("read", "math"), ("grade", "math"), ("read", "python"), ("grade", "python"), ("feedback", "python-partial")]
        assert all(item["reserve"] == "0.08" for item in quote["operations"])
        assert not sent
        assert client.get("/api/v1/providers").json()["budget"]["limit"] == "0"
        assert client.post(ENDPOINT, json={**payload, "nonce": quote["nonce"], "token": "0"*64}).status_code == 409

        def reply(request):
            assert request.url == "https://api.openai.com/v1/responses"
            assert request.headers["openai-project"] == "proj_fictif"
            assert request.headers["authorization"] == "Bearer cle-fictive-pas-un-secret"
            body = json.loads(request.content)
            contents = body["input"][0]["content"]
            incoming = json.loads(contents[0]["text"])
            if "observations" in incoming:
                assert len(contents) == 1
                observation = next(item for item in incoming["observations"] if item["points"] != item["max"])
                evidence = {field: observation[field] for field in ("criterion_id", "region_id", "question")}
                assert "return n + n" in observation["text"]
                evidence["quote"] = "return n + n"
                payload = {"copy_id": incoming["copy_id"],
                           "annotations": [{**evidence, "text": "Remplacez l’addition par une multiplication."}],
                           "appreciation": {"text": "Vérifiez le calcul du carré avec une entrée égale à trois.", "evidence": [evidence]},
                           "summary": {"text": "Le calcul doit produire le carré de l’argument.", "evidence": [evidence]}}
                sent.append(("feedback", "python-partial"))
                return httpx.Response(200, json=response(payload, id="resp_fictif_brouillons"),
                                      headers={"x-request-id": "req_fictif_brouillons"})
            fixture = "python" if incoming["profile"] == CASES["python"]["profile"] else "math"
            case = CASES[fixture]
            if len(contents) == 2:
                label = "read"
                assert "reference" not in incoming
                row, = reading()["regions"]
                row.update(page_id=incoming["page_ids"][0], kind="code" if fixture == "python" else "formula",
                           text=case["literal"])
                output = {"regions": [row]}
            else:
                label = "grade"
                assert incoming["reference"] == case["reference"]
                region, = incoming["regions"]
                output = {"proposals": [{"criterion_id": key, "points": points, "region_id": region["id"],
                           "quote": region["text"].splitlines()[1 if key == "M1" else -1],
                           "observation": "Éléments fictifs examinés.",
                           "contradiction": False} for key, points in case["expected_points"].items()]}
            sent.append((label, fixture))
            return httpx.Response(200, json=response(output, id=f"resp_fictif_{len(sent)}"),
                                  headers={"x-request-id":f"req_fictif_{len(sent)}"})

        transport(monkeypatch, providers, reply)
        params = {**payload, "nonce": quote["nonce"], "token": quote["token"]}
        start = client.post(ENDPOINT, json=params, headers={"Idempotency-Key":"qualification-fictive-1"})
        assert start.status_code == 202, start.text
        ids = [job["id"] for job in start.json()["jobs"]]
        assert [job["id"] for job in client.post(ENDPOINT, json=params).json()["jobs"]] == ids
        assert client.get("/api/v1/providers").json()["budget"]["reserved"] == "0.4"
        assert len(ids) == 5 and not sent
        next_job()
        assert not client.get("/api/v1/providers").json()["openai"]["qualified"]
        next_job()
        next_job()
        qualified = client.get("/api/v1/providers").json()["openai"]["qualified"]["vision-test"]
        assert set(qualified) == {"read"}
        next_job()
        assert set(client.get("/api/v1/providers").json()["openai"]["qualified"]["vision-test"]) == {"read", "grade"}
        next_job()
        status = client.get(ENDPOINT).json()
        assert status["current_project"] and all(job["verified"] for job in status["jobs"]), status
        assert all(job["state"] == "succeeded" and job["usage"]["total_tokens"] == 34 for job in status["jobs"])
        assert all(job["attempts_sent"] == 1 for job in status["jobs"])
        assert len({job["request_id"] for job in status["jobs"]}) == 5
        assert sent == [("read", "math"), ("grade", "math"), ("read", "python"), ("grade", "python"),
                        ("feedback", "python-partial")]
        all_providers = client.get("/api/v1/providers").json()
        assert set(all_providers["openai"]["qualified"]["vision-test"]) == {"read", "grade", "feedback"}
        trial = all_providers["chatgpt"]["plan_trial"]
        if historic_count is None:
            assert trial is None
        else:
            assert trial["used"] == historic_count and trial["reserved"] == 0
        assert all_providers["budget"]["limit"] == "5" and all_providers["budget"]["used"] == "0.4"
        for copy_id, before in origin_copies.items():
            assert client.get(f"/api/v1/copies/{copy_id}").json() == before

        # A project with four completed operations (e.g. from the previous release)
        # extends the qualification with only the new feedback operation.
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE job SET state='failed',result=NULL WHERE id=?", (ids[-1],))
        extension = client.post(ENDPOINT + "/preview", json=payload).json()
        assert extension["max_sends"] == 1
        assert extension["operations"][0]["kind"] == "feedback"
        assert set(step["job_id"] for step in extension["reused"]) == set(ids[:-1])

        case = history["copies"][0]
        path = f"/api/v1/copies/{case['copy_id']}/jobs"
        run = {"version":origin_copies[case["copy_id"]]["copy"]["version"], "kind":"read", "provider":"openai",
               "model":"vision-test", "estimate":"0.05"}
        assert client.post(path, json=run).status_code == 409
        prepared = client.post(path+"/preview", json=run).json()
        assert prepared["preview_token"]
        accepted = client.post(path, json={**run, "preview_token":prepared["preview_token"],
                                          "account_stamp":prepared["account"]["stamp"]})
        assert accepted.status_code == 202, accepted.text
        assert len(sent) == 5  # Nominal work is accepted only into the fixture queue; never run here.
    finally:
        client.close()
