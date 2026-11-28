from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from atelier import provider_siwc, providers
from atelier.provider_storage import save_record
from test_receipts import browser


def test_provider_config_one_write_per_expected_revision(tmp_path, monkeypatch):
    from atelier.api import create_app

    store = create_app(tmp_path).state.store
    monkeypatch.setattr(providers, "_secret_service_available", lambda: False)
    with browser(store) as first, browser(store) as second:
        endpoint = "/api/v1/providers"
        status = first.get(endpoint).json()
        initial = status["openai"]["revision"]
        initial_budget = status["budget"]
        barrier = Barrier(2)

        def configure(client, project):
            barrier.wait(timeout=5)
            payload = {"api_key": "fictive-secret", "project": project, "revision": initial}
            return payload, client.put(endpoint, json=payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(configure, first, "fictif_A"), pool.submit(configure, second, "fictif_B")]
            responses = [write.result(timeout=10) for write in writes]
        assert sorted(response.status_code for _, response in responses) == [200, 409]
        winner, _ = next(pair for pair in responses if pair[1].status_code == 200)
    with browser(store) as restarted:
        stale = restarted.put(endpoint, json=winner)
        assert stale.status_code == 409
        current = restarted.get(endpoint).json()
        assert current["openai"]["project"] == winner["project"]
        assert current["openai"]["revision"] != initial
        assert stale.json()["detail"]["current_revision"] == current["openai"]["revision"]
        assert current["budget"] == initial_budget
        assert "fictive-secret" not in stale.text + str(current)


def test_canceled_generation_cannot_select_or_revoke_a_chatgpt_account(tmp_path, monkeypatch):
    from atelier.api import create_app

    store = create_app(tmp_path).state.store
    accounts = "a" * 64, "b" * 64
    for account in accounts:
        save_record(store.config, provider_siwc._account_file(account), {
            "account_id": account, "client_id": "oaiapp_fictif", "issuer": provider_siwc.ISSUER,
            "subject": "fictif", "email": "fictif@example.invalid", "access_token": "fictif-acces",
            "refresh_token": "fictif-renouvellement", "scopes": list(provider_siwc.PLAN_SCOPES),
            "expires_at": time.time() + 120,
        })
    save_record(store.config, provider_siwc.INDEX, {"active_account": accounts[0], "accounts": list(accounts)})
    revoked = []
    monkeypatch.setattr(provider_siwc, "_revoke_refresh", lambda *_: revoked.append(1))
    with browser(store) as client:
        endpoint = "/api/v1/providers"
        previous = client.get(endpoint).json()["chatgpt"]["revision"]
        change = client.put(endpoint, json={"provider": "chatgpt", "action": "select",
                                            "account_id": accounts[1], "revision": previous})
        assert change.status_code == 200, change.text
        assert change.json()["chatgpt"]["active_account"] == accounts[1]
        for action in ["select", "disconnect"]:
            stale = client.put(endpoint, json={"provider": "chatgpt", "action": action,
                                               "account_id": accounts[0], "revision": previous})
            assert stale.status_code == 409
        assert client.get(endpoint).json()["chatgpt"]["active_account"] == accounts[1]
        assert not revoked


def test_pending_signin_link_can_be_recovered_without_new_attempt_or_remote_exchange(tmp_path, monkeypatch):
    from atelier.api import create_app

    store = create_app(tmp_path).state.store
    opened, exchanged = [], []
    monkeypatch.setattr(provider_siwc.webbrowser, "open", lambda url, **_: opened.append(url) or True)
    monkeypatch.setattr(provider_siwc, "_token_exchange", lambda grant: exchanged.append(grant))
    start = "/api/v1/providers/chatgpt/signin"
    endpoint = start + "/reprise"
    with browser(store) as requester:
        assert requester.post(start, json={}).status_code == 200
    with browser(store) as reloaded:
        assert reloaded.get(endpoint).status_code == 403
        public = reloaded.get("/api/v1/providers")
        assert "authorization_url" not in public.text and "code_challenge" not in public.text
        resumed = reloaded.get(endpoint)
        assert resumed.status_code == 200
        assert resumed.headers["Cache-Control"] == "no-store"
        assert resumed.json()["authorization_url"] == opened[0]
        assert reloaded.get(endpoint, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        query = parse_qs(urlsplit(opened[0]).query)
        with httpx.Client(trust_env=False, timeout=5) as loopback:
            loopback.get(query["redirect_uri"][0], params={"state": query["state"][0], "error": "access_denied"})
        assert reloaded.get(endpoint).json()["authorization_url"] is None
    assert len(opened) == 1 and not exchanged
