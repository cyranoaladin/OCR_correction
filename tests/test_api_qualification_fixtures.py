"""Four small fixture checks with intercepted transport only."""

import base64
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest

from test_providers import providers, reading, response, transport


@pytest.mark.parametrize("fixture", ["math", "python"])
def test_read_fixture_only_sends_its_prepared_image_and_literal_survives(
        fixture, providers, tmp_path, monkeypatch):
    from atelier.api_qualification_fixtures import fixture_manifest, run_fixture
    from atelier.qualification_fixtures import CASES

    providers.configure_provider(tmp_path, {"api_key": "fixture-only-fictitious"})
    identity = providers.provider_identity(tmp_path, "openai")
    manifest = fixture_manifest(fixture, "read")
    assert manifest == fixture_manifest(fixture, "read")
    literal = CASES[fixture]["literal"]
    calls = []

    def reply(request):
        body = json.loads(request.content)
        context, image = body["input"][0]["content"]
        payload = json.loads(context["text"])
        assert set(payload) == {"page_ids", "profile", "question_ids", "language"}
        assert "reference" not in payload and literal not in context["text"]
        actual = base64.b64decode(image["image_url"].split(",", 1)[1])
        assert hashlib.sha256(actual).hexdigest() == manifest["image_sha256"]
        row, = reading()["regions"]
        row.update(page_id=payload["page_ids"][0], kind="formula" if fixture == "math" else "code", text=literal)
        calls.append(payload)
        return httpx.Response(200, json=response({"regions": [row]}), headers={"x-request-id": "req_fixture"})

    transport(monkeypatch, providers, reply)
    result = run_fixture(SimpleNamespace(config=tmp_path), {"kind": "qualify_read", "provider": "openai",
                         "model": "fictionnel-01"}, identity, fixture)
    assert result["result"]["regions"][0]["text"] == literal
    assert result["pedagogical_validated"] is True and result["fixture"] == fixture
    assert result["image_hashes"] == [manifest["image_sha256"]]
    assert result["usage"]["total_tokens"] == 34 and result["request_id"] == "req_fixture"
    assert len(calls) == 1
    assert fixture_manifest("math", "read")["image_sha256"] != fixture_manifest("python", "read")["image_sha256"]


@pytest.mark.parametrize("fixture", ["math", "python"])
def test_correction_has_no_oracle_on_wire_and_points_require_citations(
        fixture, providers, tmp_path, monkeypatch):
    from atelier.api_qualification_fixtures import fixture_manifest, run_fixture
    from atelier.qualification_fixtures import CASES

    providers.configure_provider(tmp_path, {"api_key": "fixture-only-fictitious"})
    identity = providers.provider_identity(tmp_path, "openai")
    case = CASES[fixture]
    manifest = fixture_manifest(fixture, "grade")
    calls = []
    evidence = {"M1": "x² = 4", "M2": "x = 2 ou x = −2", "P1": "n * n", "P2": "    return n * n"}

    def reply(request):
        body = json.loads(request.content)
        item, = body["input"][0]["content"]
        payload = json.loads(item["text"])
        assert payload == manifest["payload"]
        assert "expected_points" not in item["text"] and "observation" not in item["text"]
        assert manifest["image_sha256"] is None
        region, = payload["regions"]
        assert region["text"] == case["literal"]
        proposals = [{"criterion_id": criterion, "points": points, "region_id": region["id"],
                      "quote": evidence[criterion],
                      "observation": "Le passage cité justifie la décision.", "contradiction": False}
                     for criterion, points in case["expected_points"].items()]
        calls.append(payload)
        if len(calls) == 2:
            proposals[0]["quote"] = "Preuve inventée."
        if len(calls) == 3:
            proposals[0]["points"] = "0"
        return httpx.Response(200, json=response({"proposals": proposals}), headers={"x-request-id": "req_grade_fixture"})

    transport(monkeypatch, providers, reply)
    job = {"kind": "qualify_grade", "provider": "openai", "model": "fictionnel-01"}
    store = SimpleNamespace(config=tmp_path)
    assert run_fixture(store, job, identity, fixture)["pedagogical_validated"]
    for _ in range(2):
        with pytest.raises(providers.ProviderError) as failure:
            run_fixture(store, job, identity, fixture)
        assert failure.value.code == "invalid_response"
        assert failure.value.usage["total_tokens"] == 34
        assert failure.value.details["request_id"] == "req_grade_fixture"


@pytest.mark.parametrize("fixture,incorrect", [
    ("math", "x² − 4 = 0\nx² = 4\nx = 4"),
    ("python", "def carre(n):\nreturn n * n"),
])
def test_altered_reading_does_not_qualify_even_after_completed_transport(
        fixture, incorrect, providers, tmp_path, monkeypatch):
    from atelier.api_qualification_fixtures import run_fixture

    providers.configure_provider(tmp_path, {"api_key": "fixture-only-fictitious"})
    identity = providers.provider_identity(tmp_path, "openai")

    def reply(request):
        payload = json.loads(json.loads(request.content)["input"][0]["content"][0]["text"])
        row, = reading()["regions"]
        row.update(page_id=payload["page_ids"][0], kind="formula" if fixture == "math" else "code", text=incorrect)
        return httpx.Response(200, json=response({"regions": [row]}))

    transport(monkeypatch, providers, reply)
    job = {"kind": "qualify_read", "provider": "openai", "model": "fictionnel-01"}
    with pytest.raises(providers.ProviderError) as failure:
        run_fixture(SimpleNamespace(config=tmp_path), job, identity, fixture)
    assert failure.value.code == "invalid_response"
    assert failure.value.details["terminal_status"] == "completed"
    assert failure.value.details["pedagogical_validated"] is False


def test_pre_send_callback_cancels_before_the_intercepted_transport(providers, tmp_path, monkeypatch):
    from atelier.api_qualification_fixtures import run_fixture

    providers.configure_provider(tmp_path, {"api_key": "fixture-only-fictitious"})
    identity = providers.provider_identity(tmp_path, "openai")
    transport(monkeypatch, providers, lambda _: pytest.fail("aucun envoi attendu"))
    assert run_fixture(SimpleNamespace(config=tmp_path),
                       {"kind": "qualify_read", "provider": "openai", "model": "fictionnel-01"},
                       identity, "math", before_request=lambda: False) is None
