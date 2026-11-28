import base64
import importlib
import io
import json
import os
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from PIL import Image


@pytest.fixture
def providers(monkeypatch):
    module = importlib.import_module("atelier.providers")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_PROJECT_ID", raising=False)
    monkeypatch.delenv("OPENAI_ORGANIZATION", raising=False)
    monkeypatch.setattr(module, "_secret_service_available", lambda: False)
    return module


def jpeg():
    with io.BytesIO() as buffer:
        Image.new("RGB", (16, 16), "white").save(buffer, "JPEG")
        return buffer.getvalue()


def response(result, **extra):
    return {
        "id": "resp_example",
        "model": "fictionnel-01",
        "status": "completed",
        "usage": {"input_tokens": 14, "output_tokens": 20, "total_tokens": 34},
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": json.dumps(result)}],
            },
        ],
        **extra,
    }


def reading():
    return {"regions": [{
        "page_id": "source-1", "box": [0.1, 0.2, 0.4, 0.3], "kind": "code",
        "text": "if x > 0:\n    y = 1", "presentation": None, "question": "Q1",
        "issue": None, "impact": 0, "alternatives": [],
        "crossed_out": False, "margin": False, "continued": False,
    }]}


def transport(monkeypatch, providers, handler):
    monkeypatch.setattr(
        providers, "_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_api_configuration_keeps_key_private_and_balance_unknown(providers, tmp_path):
    state = providers.configure_provider(tmp_path, {
        "api_key": "demo-fictive-key", "project": "proj_test",
    })
    assert state["openai"]["configured"]
    assert state["openai"]["project"] == "proj_test"
    assert state["openai"]["balance"] is None
    assert "demo-fictive-key" not in json.dumps(state)
    secret = next(path for path in tmp_path.iterdir() if "demo-fictive-key" in path.read_text())
    assert secret.stat().st_mode & 0o777 == 0o600
    original = providers.provider_identity(tmp_path, "openai")
    providers.configure_provider(tmp_path, {"api_key": "different-fictive-key"})
    assert providers.provider_identity(tmp_path, "openai") != original


def test_api_sends_inline_jpeg_and_fidelity_instructions(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "fictive", "project": "proj_test"})
    image = jpeg()

    def handler(req):
        assert req.url == "https://api.openai.com/v1/responses"
        assert req.headers["Authorization"] == "Bearer fictive"
        assert req.headers["OpenAI-Project"] == "proj_test"
        body = json.loads(req.content)
        assert body["store"] is False and body["max_output_tokens"] > 0
        assert "répare" in body["instructions"]
        assert body["text"]["format"]["strict"] is True
        assert body["input"][0]["content"][1]["image_url"] == (
            "data:image/jpeg;base64," + base64.b64encode(image).decode()
        )
        return httpx.Response(200, json=response(reading()))

    transport(monkeypatch, providers, handler)
    result = providers.infer(
        tmp_path, "openai", "fictionnel-01", "read", {"page_ids": ["source-1"]}, [image]
    )
    assert result["result"] == reading()
    assert result["usage"]["input_tokens"] == 14
    assert result["response_id"] == "resp_example"
    assert result["prompt_version"] == "1.1"


@pytest.mark.parametrize("status,remote_code,expected", [
    (401, "invalid_api_key", "auth"),
    (429, "rate_limit_exceeded", "rate_limit"),
    (429, "credit_balance_exhausted", "quota"),
    (429, "project_spend_limit_exceeded", "quota"),
    (400, "invalid_request_error", "invalid_input"),
    (503, "service_unavailable", "unavailable"),
])
def test_api_error_classes_and_redaction(providers, tmp_path, monkeypatch, status, remote_code, expected):
    providers.configure_provider(tmp_path, {"api_key": "fictive"})

    def handler(_):
        return httpx.Response(status, headers={"Retry-After": "7"},
                              json={"error": {"code": remote_code, "message": "fictive"}})

    transport(monkeypatch, providers, handler)
    with pytest.raises(providers.ProviderError) as caught:
        providers.infer(tmp_path, "openai", "fake", "grade", {}, [])
    assert caught.value.code == expected
    assert "fictive" not in str(caught.value)
    if expected == "rate_limit":
        assert caught.value.retry_after == 7


def test_completed_but_invalid_result_is_not_accepted(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "fictive"})
    bad = reading()
    bad["regions"][0]["box"][0] = 0.95
    transport(monkeypatch, providers, lambda _: httpx.Response(200, json=response(bad)))
    with pytest.raises(providers.ProviderError, match="schéma"):
        providers.infer(tmp_path, "openai", "fake", "read", {}, [jpeg()])


@pytest.mark.parametrize("remote,code", [
    (response({}, status="incomplete"), "incomplete"),
    (response({}, output=[{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]),
     "refusal"),
    (response({}, output=[]), "invalid_response"),
])
def test_incomplete_refused_and_empty_are_different(providers, tmp_path, monkeypatch, remote, code):
    providers.configure_provider(tmp_path, {"api_key": "fictive"})
    transport(monkeypatch, providers, lambda _: httpx.Response(200, json=remote))
    with pytest.raises(providers.ProviderError) as caught:
        providers.infer(tmp_path, "openai", "fake", "grade", {}, [])
    assert caught.value.code == code
    assert caught.value.usage["input_tokens"] == 14


def test_api_model_list_does_not_qualify_model(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "fictive"})
    transport(monkeypatch, providers, lambda _: httpx.Response(200, json={"data": [{"id": "model-a"}]}))
    assert providers.provider_models(tmp_path, "openai") == ["model-a"]
    assert not providers.provider_status(tmp_path)["openai"]["qualified"]


def test_signin_registers_with_stable_host_and_rejects_wrong_state(providers, tmp_path, monkeypatch):
    siwc = importlib.import_module("atelier.provider_siwc")
    first = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback")
    second = siwc.signin_attempt(tmp_path, "http://127.0.0.1:23456/auth/callback")
    first_params = parse_qs(urlsplit(first.url).query)
    second_params = parse_qs(urlsplit(second.url).query)
    assert first_params["client_id"] == ["dynamic_agent_client"]
    assert first_params["ext_agent_host_id"] == second_params["ext_agent_host_id"]
    assert first_params["state"] != second_params["state"]
    assert first_params["code_challenge_method"] == ["S256"]
    assert first.verifier not in first.url
    assert "chatgpt.tokens.use.direct" in first_params["scope"][0]
    with pytest.raises(providers.ProviderError, match="session"):
        siwc.complete_signin(tmp_path, first, {"state": "mismatch", "code": "fictif"})
    assert not providers.provider_status(tmp_path)["chatgpt"]["configured"]


def test_signin_validates_identity_and_binds_account_before_exposing_catalog(
    providers, monkeypatch, tmp_path
):
    siwc = importlib.import_module("atelier.provider_siwc")
    attempt = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback")

    def exchange(grant):
        assert grant["client_id"] == "oaiapp_test"
        assert grant["code_verifier"] == attempt.verifier
        assert grant["redirect_uri"] == "http://127.0.0.1:12345/auth/callback"
        return {"id_token": "identity", "access_token": "access", "refresh_token": "refresh",
                "expires_in": 3600, "token_type": "Bearer", "scope": "openid resource.invoke chatgpt.tokens.use.direct"}

    def verify(identity, client, nonce):
        assert (identity, client, nonce) == ("identity", "oaiapp_test", attempt.nonce)
        return {"sub": "subject-example", "email": "compte-fictif@example.com", "email_verified": True}

    monkeypatch.setattr(siwc, "_token_exchange", exchange)
    monkeypatch.setattr(siwc, "_verify_id_token", verify)
    siwc.complete_signin(tmp_path, attempt, {
        "state": attempt.state, "code": "code-example", "client_id": "oaiapp_test",
    })
    state = providers.provider_status(tmp_path)["chatgpt"]
    assert state["configured"]
    assert "access_token" not in json.dumps(state)
    assert not state["qualified"]

    def models(req):
        assert req.headers["Authorization"] == "Bearer access"
        return httpx.Response(200, json={"models": [
            {"slug": "hidden", "visibility": "hidden"},
            {"slug": "listed", "visibility": "list", "display_name": "Modèle fictif"},
        ]})

    transport(monkeypatch, providers, models)
    assert providers.provider_models(tmp_path, "chatgpt") == ["listed"]


@pytest.mark.parametrize("completed", [False, True])
def test_siwc_requires_terminal_stream_event_and_preview_parameters(
    providers, monkeypatch, tmp_path, completed
):
    siwc = importlib.import_module("atelier.provider_siwc")
    monkeypatch.setattr(siwc, "access_credentials", lambda *args: ("plan-credential", "bound-id"))

    def handler(req):
        assert req.headers["Authorization"] == "Bearer plan-credential"
        body = json.loads(req.content)
        assert body["store"] is False and body["stream"] is True
        assert not {"max_output_tokens", "background", "tools", "previous_response_id"} & body.keys()
        event = {"type": "response.output_text.delta", "delta": '{"regions":[]}'}
        lines = ["data: " + json.dumps(event) + "\n\n"]
        if completed:
            event = {"type": "response.completed", "response": response({"regions": []})}
            lines.append("data: " + json.dumps(event) + "\n\n")
        return httpx.Response(200, text="".join(lines), headers={"Content-Type": "text/event-stream"})

    transport(monkeypatch, providers, handler)
    if completed:
        assert providers.infer(tmp_path, "chatgpt", "fake", "read", {}, [jpeg()])["result"] == {"regions": []}
    else:
        with pytest.raises(providers.ProviderError) as caught:
            providers.infer(tmp_path, "chatgpt", "fake", "read", {}, [jpeg()])
        assert caught.value.code == "outcome_unknown"


def test_reader_rejects_a_reference_before_opening_network(providers, tmp_path, monkeypatch):
    def forbidden():
        pytest.fail("La lecture indépendante a tenté un envoi.")
    monkeypatch.setattr(providers, "_http_client", forbidden)
    with pytest.raises(providers.ProviderError, match="lecture indépendante"):
        providers.infer(tmp_path, "openai", "fake", "read",
                        {"page_ids": ["p"], "corrige": "réponse attendue"}, [jpeg()])


def test_inference_rejects_a_changed_connection_before_network(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "old-fictive"})
    expected = providers.provider_identity(tmp_path, "openai")
    providers.configure_provider(tmp_path, {"api_key": "new-fictive"})

    def forbidden():
        pytest.fail("L'inférence sur une connexion remplacée a tenté un envoi.")

    monkeypatch.setattr(providers, "_http_client", forbidden)
    with pytest.raises(providers.ProviderError, match="changé"):
        providers.infer(tmp_path, "openai", "fake", "grade", {}, [], expected_identity=expected)


def test_openai_qualification_is_bound_to_model_task_and_connection(providers, tmp_path, monkeypatch):
    providers.configure_provider(tmp_path, {"api_key": "initial-key"})
    identity = providers.provider_identity(tmp_path, "openai")
    transport(monkeypatch, providers, lambda _: httpx.Response(200, json=response(reading())))
    result = providers.infer(
        tmp_path, "openai", "test-model", "read", {"page_ids": ["source-1"]}, [jpeg()],
        expected_identity=identity,
    )
    with pytest.raises(providers.ProviderError):
        providers.record_qualification(tmp_path, "openai", "different-model", "read", result, identity)
    with pytest.raises(providers.ProviderError):
        providers.record_qualification(tmp_path, "openai", "test-model", "grade", result, identity)
    providers.record_qualification(tmp_path, "openai", "test-model", "read", result, identity)
    state = providers.provider_status(tmp_path)["openai"]["qualified"]
    assert set(state["test-model"]) == {"read"}
    providers.configure_provider(tmp_path, {"project": "another_project"})
    assert not providers.provider_status(tmp_path)["openai"]["qualified"]


def test_id_token_verifies_signature_claims_and_nonce(providers, tmp_path, monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    siwc = importlib.import_module("atelier.provider_siwc")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "test-key"
    monkeypatch.setattr(siwc, "_auth_json", lambda method, url: {"keys": [jwk]})
    claims = {"sub": "id-fictif", "aud": "oaiapp_test", "nonce": "nonce",
              "exp": int(time.time()) + 600, "iat": int(time.time()), "iss": siwc.ISSUER}
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})
    assert siwc._verify_id_token(token, "oaiapp_test", "nonce")["sub"] == "id-fictif"
    with pytest.raises(providers.ProviderError):
        siwc._verify_id_token(token, "oaiapp_test", "wrong-nonce")
    with pytest.raises(providers.ProviderError):
        siwc._verify_id_token(token, "oaiapp_other", "nonce")
    different_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims, different_key, algorithm="RS256", headers={"kid": "test-key"})
    with pytest.raises(providers.ProviderError):
        siwc._verify_id_token(forged, "oaiapp_test", "nonce")


def test_refresh_rotates_token_and_logout_keeps_registration_mapping(providers, tmp_path, monkeypatch):
    siwc = importlib.import_module("atelier.provider_siwc")
    from atelier.provider_storage import load_record, save_record

    attempt = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback")
    monkeypatch.setattr(siwc, "_verify_id_token", lambda *args: {"sub": "fictif"})
    monkeypatch.setattr(siwc, "_token_exchange", lambda grant: {
        "id_token": "identity", "access_token": "old-access", "refresh_token": "old-refresh",
        "expires_in": 3600, "token_type": "Bearer", "scope": siwc.SCOPES,
    })
    account_id = siwc.complete_signin(tmp_path, attempt, {
        "state": attempt.state, "code": "test-code", "client_id": "oaiapp_test",
    })
    file = siwc._account_file(account_id)
    record = load_record(tmp_path, file)
    record["expires_at"] = time.time() - 10
    save_record(tmp_path, file, record)

    def refresh(grant):
        assert grant["refresh_token"] == "old-refresh"
        assert grant["client_id"] == "oaiapp_test"
        return {"access_token": "new-access", "refresh_token": "new-refresh",
                "expires_in": 3600, "token_type": "Bearer"}

    monkeypatch.setattr(siwc, "_token_exchange", refresh)
    assert siwc.access_credentials(tmp_path) == ("new-access", account_id)
    assert load_record(tmp_path, file)["refresh_token"] == "new-refresh"

    def revoke(record):
        assert record["refresh_token"] == "new-refresh"
        return False

    monkeypatch.setattr(siwc, "_revoke_refresh", revoke)
    state = providers.configure_provider(tmp_path, {"provider": "chatgpt", "action": "disconnect"})
    assert state["chatgpt"]["revocation_confirmed"] is False
    assert not state["chatgpt"]["configured"]
    assert not load_record(tmp_path, file).get("access_token")
    assert not load_record(tmp_path, file).get("refresh_token")
    returning = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback", account_id)
    assert returning.client_id == "oaiapp_test"


def test_browser_callback_rejects_wrong_host_and_wrong_state_then_completes(
    providers, tmp_path, monkeypatch
):
    siwc = importlib.import_module("atelier.provider_siwc")
    monkeypatch.setattr(siwc, "_verify_id_token", lambda *args: {"sub": "fictif"})
    monkeypatch.setattr(siwc, "_token_exchange", lambda grant: {
        "id_token": "identity", "access_token": "access", "refresh_token": "refresh",
        "expires_in": 3600, "token_type": "Bearer", "scope": siwc.SCOPES,
    })
    opened = []
    monkeypatch.setattr(siwc.webbrowser, "open", lambda url, **_: opened.append(url) or True)
    assert providers.start_chatgpt_signin(tmp_path)["state"] == "pending"
    query = parse_qs(urlsplit(opened[0]).query)
    callback = query["redirect_uri"][0]
    with httpx.Client(trust_env=False, timeout=5) as browser:
        assert browser.get(callback, headers={"Host": "original.example.org"}).status_code == 404
        assert browser.get(callback, params={"state": "wrong-nonce"}).status_code == 400
        legitimate = browser.get(callback, params={
            "state": query["state"][0], "code": "fictional-code", "client_id": "oaiapp_test",
        })
    assert legitimate.status_code == 200
    assert legitimate.headers["Cache-Control"] == "no-store"
    assert providers.provider_status(tmp_path)["chatgpt"]["signin"]["state"] == "succeeded"


def test_siwc_plan_limit_requests_user_action_and_preserves_provider_reference(
    providers, monkeypatch, tmp_path
):
    siwc = importlib.import_module("atelier.provider_siwc")
    monkeypatch.setattr(siwc, "access_credentials", lambda *args: ("plan-credential", "bound-id"))
    transport(monkeypatch, providers, lambda req: httpx.Response(
        429, headers={"x-request-id": "req_fictive"},
        json={"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "excess"}},
    ))
    with pytest.raises(providers.ProviderError) as caught:
        providers.infer(tmp_path, "chatgpt", "fake", "grade", {}, [])
    assert caught.value.code == "quota"
    assert caught.value.remote_code == "subscription_sharing_usage_limit_exceeded"
    assert caught.value.request_id == "req_fictive"
    assert caught.value.http_status == 429


def test_signin_without_plan_grant_retains_registration_only(providers, monkeypatch, tmp_path):
    siwc = importlib.import_module("atelier.provider_siwc")
    attempt = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback")
    monkeypatch.setattr(siwc, "_verify_id_token", lambda *args: {"sub": "fictif"})
    monkeypatch.setattr(siwc, "_token_exchange", lambda grant: {"id_token": "identity", "scope": "openid"})
    with pytest.raises(providers.ProviderError, match="autorisation"):
        siwc.complete_signin(tmp_path, attempt, {
            "state": attempt.state, "code": "test-code", "client_id": "oaiapp_test",
        })
    state = providers.provider_status(tmp_path)["chatgpt"]
    assert not state["configured"]
    saved = state["accounts"][0]
    assert not saved["plan_allowed"]
    returning = siwc.signin_attempt(tmp_path, "http://127.0.0.1:12345/auth/callback", saved["id"])
    assert parse_qs(urlsplit(returning.url).query)["prompt"] == ["consent"]
