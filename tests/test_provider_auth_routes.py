import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from atelier.api import create_app
from atelier.provider_storage import load_record, save_record
from test_providers import providers, transport

LOCAL = "http://127.0.0.1:8765"


def test_http_signin_selection_restart_renewal_and_logout(providers, tmp_path, monkeypatch):
    siwc = providers.provider_siwc
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "test-key"
    opened, exchanged = [], []
    monkeypatch.setattr(siwc.webbrowser, "open", lambda url, **_: opened.append(url) or True)
    monkeypatch.setattr(siwc, "_auth_json", lambda method, url: {"keys": [jwk]})

    def exchange(grant):
        exchanged.append(grant)
        if grant["grant_type"] == "refresh_token":
            assert grant["refresh_token"] == "private-refresh-oaiapp_second"
            return {"access_token": "rotated-private-access", "refresh_token": "rotated-private-refresh",
                    "expires_in": 3600, "token_type": "Bearer"}
        params = parse_qs(urlsplit(opened[-1]).query)
        client_id = grant["client_id"]
        now = int(time.time())
        signed = jwt.encode({"aud": client_id, "nonce": params["nonce"][0], "sub": "same-user",
                             "exp": now + 600, "iat": now, "iss": siwc.ISSUER},
                            key, algorithm="RS256", headers={"kid": "test-key"})
        assert grant["redirect_uri"] == params["redirect_uri"][0]
        return {"id_token": signed, "access_token": f"private-access-{client_id}",
                "refresh_token": f"private-refresh-{client_id}", "expires_in": 3600,
                "token_type": "Bearer", "scope": siwc.SCOPES}

    monkeypatch.setattr(siwc, "_token_exchange", exchange)
    client = TestClient(create_app(tmp_path), base_url=LOCAL, headers={"X-Atelier": "1"})
    config = client.app.state.store.config

    def signin(registration, account_id=None):
        result = client.post("/api/v1/providers/chatgpt/signin",
                             json={"account_id": account_id} if account_id else {})
        assert result.status_code == 200
        assert result.json() == {"state": "pending"}
        query = parse_qs(urlsplit(opened[-1]).query)
        with httpx.Client(trust_env=False, timeout=5) as browser:
            reply = browser.get(query["redirect_uri"][0], params={
                "state": query["state"][0], "code": "code-test",
                **({"client_id": registration} if not account_id else {}),
            })
        assert reply.status_code == 200
        assert reply.headers["Referrer-Policy"] == "no-referrer"
        assert "Connexion ChatGPT enregistrée" in reply.text

    signin("oaiapp_first")
    initial = client.get("/api/v1/providers").json()["chatgpt"]["active_account"]
    signin("oaiapp_second")
    state = client.get("/api/v1/providers").json()["chatgpt"]
    assert state["active_account"] == initial
    second = next(item["id"] for item in state["accounts"] if item["id"] != initial)
    assert client.put("/api/v1/providers", json={"provider": "chatgpt", "action": "select",
                                                "account_id": second}).status_code == 200
    client.close()

    # Construction d'une nouvelle instance FastAPI avec les mêmes fichiers, sans réautorisation.
    client = TestClient(create_app(tmp_path), base_url=LOCAL, headers={"X-Atelier": "1"})
    state = client.get("/api/v1/providers").json()["chatgpt"]
    assert state["configured"] and state["active_account"] == second and state["balance"] is None
    account_file = siwc._account_file(second)
    record = load_record(config, account_file)
    assert (config / account_file).stat().st_mode & 0o777 == 0o600
    record["expires_at"] = time.time() - 5
    save_record(config, account_file, record)

    def catalogue(req):
        assert req.headers["Authorization"] == "Bearer rotated-private-access"
        return httpx.Response(200, json={"models": [{"slug": "probe", "visibility": "list"}]})

    transport(monkeypatch, providers, catalogue)
    assert client.get("/api/v1/providers/chatgpt/models").json() == {"models": ["probe"]}
    assert load_record(config, account_file)["refresh_token"] == "rotated-private-refresh"
    monkeypatch.setattr(siwc, "_revoke_refresh", lambda record: record["refresh_token"] == "rotated-private-refresh")
    state = client.put("/api/v1/providers", json={"provider": "chatgpt", "action": "disconnect",
                                                 "account_id": second}).json()["chatgpt"]
    assert not state["configured"] and state["revocation_confirmed"] is True
    assert "rotated" not in json.dumps(state)
    assert "refresh_token" not in load_record(config, account_file)
    signin("oaiapp_second", second)
    assert exchanged[-1]["client_id"] == "oaiapp_second"
    queries = [parse_qs(urlsplit(url).query) for url in opened]
    assert len({query["state"][0] for query in queries}) == len(queries)
    assert len({query["ext_agent_host_id"][0] for query in queries}) == 1


def test_unusable_session_is_not_offered_as_active(providers, tmp_path):
    siwc = providers.provider_siwc
    identity = "a" * 64
    save_record(tmp_path, siwc.INDEX, {"accounts": [identity], "active_account": identity})
    save_record(tmp_path, siwc._account_file(identity), {
        "client_id": "oaiapp_example", "scopes": list(siwc.PLAN_SCOPES),
        "access_token": "unused-secret", "expires_at": time.time() - 1,
    })
    state = providers.provider_status(tmp_path)["chatgpt"]
    assert state["accounts"][0]["session"] == "reauthorize"
    assert state["accounts"][0]["plan_allowed"] is True and state["configured"] is False
    assert providers.provider_identity(tmp_path, "chatgpt") is None


def test_loopback_fallback_opens_only_authorization_and_accepts_explicit_denial(providers, tmp_path, monkeypatch):
    siwc = providers.provider_siwc
    monkeypatch.setattr(siwc.webbrowser, "open", lambda *_args, **_kwargs: False)

    def forbidden(_):
        raise AssertionError("Aucun échange après un consentement refusé.")

    monkeypatch.setattr(siwc, "_token_exchange", forbidden)
    with TestClient(create_app(tmp_path), base_url=LOCAL, headers={"X-Atelier": "1"}) as client:
        launch = client.post("/api/v1/providers/chatgpt/signin", json={})
        assert launch.status_code == 200
        url = urlsplit(launch.json()["authorization_url"])
        assert (url.scheme, url.hostname) == ("https", "auth.openai.com")
        query = parse_qs(url.query)
        assert not {"id_token_hint", "access_token", "refresh_token", "code_verifier"} & query.keys()
        with httpx.Client(trust_env=False, timeout=5) as browser:
            callback = browser.get(query["redirect_uri"][0], params={
                "state": query["state"][0], "error": "access_denied",
            })
        assert callback.status_code == 400
        state = client.get("/api/v1/providers").json()["chatgpt"]
        assert state["signin"]["state"] == "failed"
        assert not state["configured"] and state["accounts"] == []
