import json

import httpx
import pytest

from atelier.jobs import claim
from atelier.store import Store
from atelier.worker import process
from test_providers import providers, response, transport
from test_receipts import browser


BASE = "/api/v1/providers"
CAMPAIGN = BASE + "/openai/qualification"


def test_provider_preferences_allow_separate_models_and_conflicts(tmp_path, providers):
    store = Store(tmp_path / "atelier")
    store.init()
    with browser(store) as client:
        path = BASE + "/openai/default-model"
        legacy = client.put(path, json={"model": "avant-profils", "version": 1})
        assert legacy.status_code == 200
        current = client.get(BASE).json()
        initial = {"model": "avant-profils", "version": 2}
        assert current["openai"]["default_models"] == {kind: initial for kind in ("read", "grade", "verify")}
        read = client.put(path, json={"capability": "read", "model": "vision", "version": 2})
        assert read.status_code == 200
        grade = client.put(path, json={"capability": "grade", "model": "redaction", "version": 2})
        assert grade.status_code == 200
        verify = client.put(path, json={"capability": "verify", "model": "independant", "version": 2})
        assert verify.status_code == 200
        obsolete = client.put(path, json={"capability": "verify", "model": "ancien-onglet", "version": 2})
        assert obsolete.status_code == 409
        updated = client.get(BASE).json()
        assert updated["openai"]["default_models"] == {
            "read": {"model": "vision", "version": 3}, "grade": {"model": "redaction", "version": 3},
            "verify": {"model": "independant", "version": 3},
        }
        assert updated["openai"]["default_model"] == initial
        assert updated["chatgpt"]["default_models"] == current["chatgpt"]["default_models"]
        assert updated["budget"] == current["budget"]


@pytest.mark.parametrize("valid", [True, False])
def test_openai_verification_fixture_is_a_separate_single_send(tmp_path, monkeypatch, providers, valid):
    store = Store(tmp_path / "atelier")
    store.init()
    requests = []
    model = "preuve-fictive-verification"
    body = {"model": model, "ceiling": "5", "allowance": "0.40"}
    verification = {**body, "campaign": "verification"}

    def reply(request):
        wire = json.loads(request.content)
        assert wire["text"]["format"]["name"].startswith("atelier_verify_")
        (only_text,) = wire["input"][0]["content"]
        assert only_text["type"] == "input_text"
        payload = json.loads(only_text["text"])
        assert "first_verdict" not in payload and "decisions" not in payload
        flat = payload["regions"][0]["text"]
        assert "x² = 9" in flat and "x = 3" in flat
        requests.append(wire)
        proposals = [
            {"criterion_id": "V1", "points": "1", "region_id": "R1", "quote": "x² = 9",
             "observation": "La transformation est valide.", "contradiction": False},
            {"criterion_id": "V2", "points": "0.5" if valid else "1", "region_id": "R1", "quote": "x = 3",
             "observation": "Une des deux racines attendues est écrite.", "contradiction": False},
        ]
        return httpx.Response(200, json=response({"proposals": proposals}, model=model))

    transport(monkeypatch, providers, reply)
    with browser(store) as client:
        client.get("/api/v1/health")
        assert client.put(BASE, json={"provider": "openai", "api_key": "preuve-fictive",
                                      "project": "proj_verification"}).status_code == 200
        core = client.post(CAMPAIGN + "/preview", json=body)
        assert core.status_code == 200
        assert core.json()["max_sends"] == 5
        preview = client.post(CAMPAIGN + "/preview", json=verification)
        assert preview.status_code == 200, preview.text
        quote = preview.json()
        assert quote["max_sends"] == 1 and quote["reserve"] == "0.4"
        assert [op["kind"] for op in quote["operations"]] == ["verify"]
        assert client.get(BASE).json()["budget"]["reserved"] == "0"
        assert not requests
        forged = client.post(CAMPAIGN, json={**body, "nonce": quote["nonce"], "token": quote["token"]})
        assert forged.status_code == 409
        send = {**verification, "nonce": quote["nonce"], "token": quote["token"]}
        launched = client.post(CAMPAIGN, json=send)
        assert launched.status_code == 202, launched.text
        (job,) = launched.json()["jobs"]
        assert job["kind"] == "qualify_verify"
        assert client.post(CAMPAIGN, json=send).json()["jobs"][0]["id"] == job["id"]
        with store.transaction(write=True) as conn:
            task = claim(conn)
        process(store, task)
        assert len(requests) == 1
        assert client.get(CAMPAIGN).json()["jobs"] == []
        result = client.get(CAMPAIGN, params={"campaign": "verification"}).json()["jobs"][0]
        assert result["attempts_sent"] == 1
        assert result["verified"] is valid
        saved = client.get(BASE).json()["openai"]["qualified"].get(model, {})
        assert set(saved) == ({"verify"} if valid else set())
        if valid:
            repeated = client.post(CAMPAIGN + "/preview", json=verification).json()
            assert repeated["max_sends"] == 0
            assert repeated["reused"][0]["job_id"] == job["id"]
