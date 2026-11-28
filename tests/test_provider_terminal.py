import json

import httpx
import pytest

from test_providers import jpeg, providers, reading, response, transport


@pytest.mark.parametrize(("events", "code"), [
    ([{"type": "response.incomplete", "response": response({"regions": []})}], "invalid_response"),
    ([{"type": "response.failed", "response": response({"regions": []})}], "invalid_response"),
    ([{"type": "response.output_text.delta", "delta": '{"regions":[]}'}], "outcome_unknown"),
    ([{"type": "response.incomplete", "response": response({}, status="incomplete")}], "incomplete"),
    ([{"type": "response.failed", "response": response({}, status="failed", error={
        "code": "subscription_sharing_usage_unavailable"})}], "unavailable"),
])
def test_terminal_events_define_outcome_and_keep_redacted_request_metadata(
    providers, tmp_path, monkeypatch, events, code
):
    monkeypatch.setattr(providers.provider_siwc, "access_credentials", lambda *_: ("fictive-key", "bound-id"))
    transport(monkeypatch, providers, lambda _: httpx.Response(
        200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        headers={"x-request-id": "req_probe", "Content-Type": "text/event-stream"},
    ))
    with pytest.raises(providers.ProviderError) as exc:
        providers.infer(tmp_path, "chatgpt", "test", "read", {}, [jpeg()])
    assert exc.value.code == code
    assert exc.value.request_id == "req_probe"
    assert exc.value.http_status == 200


def test_interrupted_stream_preserves_observed_id_and_only_message_text(providers, tmp_path, monkeypatch):
    monkeypatch.setattr(providers.provider_siwc, "access_credentials", lambda *_: ("fictive-key", "bound-id"))
    events = [
        {"type": "response.created", "response": {"id": "resp_partiel", "model": "fictionnel-01", "status": "in_progress"}},
        {"type": "response.reasoning_text.delta", "delta": "Contenu de raisonnement à exclure"},
        {"type": "response.output_text.delta", "delta": '{"regions":'},
    ]
    transport(monkeypatch, providers, lambda _: httpx.Response(
        200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        headers={"x-request-id": "req_probe", "Content-Type": "text/event-stream"},
    ))
    with pytest.raises(providers.ProviderError) as error:
        providers.infer(tmp_path, "chatgpt", "test", "read", {}, [jpeg()])
    assert error.value.code == "outcome_unknown"
    evidence = error.value.details
    assert evidence["response_id"] == "resp_partiel"
    assert evidence["model"] == "fictionnel-01"
    assert evidence["raw_output"] == '{"regions":'
    assert len(evidence["request_sha256"]) == 64
    assert "Contenu de raisonnement" not in json.dumps(evidence)


def test_read_schema_preserves_crossed_out_margin_and_continuation(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "fictive"})
    raw = reading()
    raw["regions"][0].update(crossed_out=True, margin=True, continued=False)

    def handler(req):
        body = json.loads(req.content)
        required = body["text"]["format"]["schema"]["$defs"]["Region"]["required"]
        assert {"crossed_out", "margin", "continued"}.issubset(required)
        return httpx.Response(200, json=response(raw))

    transport(monkeypatch, providers, handler)
    parsed = providers.infer(tmp_path, "openai", "test", "read", {}, [jpeg()])
    assert parsed["result"] == raw
    assert parsed["terminal_status"] == "completed"
    assert parsed["schema_validated"] is True
    assert parsed["schema_version"] == "1.1"


def test_read_context_rejects_nested_transcription_reference(providers, tmp_path, monkeypatch):
    def forbidden():
        pytest.fail("Une transcription de référence a atteint le transport.")
    monkeypatch.setattr(providers, "_http_client", forbidden)
    with pytest.raises(providers.ProviderError, match="lecture indépendante"):
        providers.infer(tmp_path, "openai", "test", "read", {
            "page_ids": ["page"],
            "pages": [{"page_id": "page", "id": {"reference": "résultat attendu"}, "width": 123}],
        }, [jpeg()])
