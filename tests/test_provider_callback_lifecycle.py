"""Returned OAuth callbacks use only loopback and fabricated identities."""

from pathlib import Path
from threading import Event, current_thread
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from atelier import provider_siwc as siwc


def test_old_callback_cannot_expire_new_attempt(tmp_path: Path, monkeypatch):
    urls, exchanges, old_threads = [], [], []
    old_close_started, allow_old_close = Event(), Event()
    close = siwc._LoopbackServer.server_close

    def coordinated_close(server):
        if server.server_port == first_port:
            old_threads.append(current_thread())
            old_close_started.set()
            assert allow_old_close.wait(5)
        return close(server)

    monkeypatch.setattr(siwc.webbrowser, "open", lambda url, **_: urls.append(url) or True)
    monkeypatch.setattr(siwc, "_verify_id_token", lambda *args: {"sub": "fictif"})
    monkeypatch.setattr(siwc, "_token_exchange", lambda grant: exchanges.append(grant) or {
        "id_token": "identity", "access_token": "access", "refresh_token": "refresh",
        "expires_in": 3600, "token_type": "Bearer", "scope": siwc.SCOPES,
    })

    assert siwc.start_browser_signin(tmp_path)["state"] == "pending"
    first = parse_qs(urlsplit(urls[0]).query)
    first_callback = first["redirect_uri"][0]
    first_port = urlsplit(first_callback).port
    monkeypatch.setattr(siwc._LoopbackServer, "server_close", coordinated_close)
    with httpx.Client(trust_env=False, timeout=5) as browser:
        try:
            assert browser.get(first_callback, params={
                "state": first["state"][0], "code": "fictional-code", "client_id": "oaiapp_test",
            }).status_code == 200
            assert old_close_started.wait(5)
            assert siwc.start_browser_signin(tmp_path)["state"] == "pending"
            second = parse_qs(urlsplit(urls[1]).query)
            expected = urls[1]
            assert siwc.resume_browser_signin(tmp_path) == expected
        finally:
            allow_old_close.set()
        try:
            assert old_threads
            old_threads[0].join(5)
            assert not old_threads[0].is_alive()
            assert siwc.status(tmp_path)["signin"]["state"] == "pending"
            assert siwc.resume_browser_signin(tmp_path) == expected
        finally:
            browser.get(second["redirect_uri"][0], params={
                "state": second["state"][0], "error": "access_denied",
            })
    assert len(exchanges) == 1


def test_start_does_not_return_pending_after_own_expiration(tmp_path: Path, monkeypatch):
    clock = [10.0]
    listener_done = Event()
    closed = siwc._LoopbackServer.server_close

    def browser_blocked_after_listener_started(*args, **kwargs):
        clock[0] += 301.0
        assert listener_done.wait(5)
        return True

    def mark_closed(server):
        closed(server)
        listener_done.set()

    monkeypatch.setattr(siwc, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(siwc.webbrowser, "open", browser_blocked_after_listener_started)
    monkeypatch.setattr(siwc._LoopbackServer, "server_close", mark_closed)
    with pytest.raises(siwc.ProviderError, match="expir"):
        siwc.start_browser_signin(tmp_path)
    assert siwc.status(tmp_path)["signin"]["state"] == "expired"
    assert siwc.resume_browser_signin(tmp_path) is None
