from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from atelier import operations
from atelier.copies import CopyPatch, patch_copy, record_decision
from atelier.grading import DecisionInput
from atelier.jobs import budget, claim, recover, set_budget
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_providers import providers, response, transport
from test_receipts import browser


@pytest.fixture
def draft(tmp_path, monkeypatch, providers):
    store, copy_id, page_id = assigned_copy(tmp_path)
    providers.configure_provider(store.config, {"api_key": "cle-fictive", "project": "proj_fictif"})
    model = "fictionnel-01"
    monkeypatch.setattr(operations, "provider_status", lambda _: {"openai": {"qualified": {model: {"feedback": True}}}})
    with store.transaction(write=True) as conn:
        set_budget(conn, "0.10")
        copy = patch_copy(conn, copy_id, CopyPatch(version=1, regions=[{
            "id": "R1", "page_id": page_id, "box": [.1, .1, .4, .1], "question": "Q1",
            "text": "x² = 4 donc x = 2.", "validated": True,
        }]))["copy"]
        copy = record_decision(conn, copy_id, DecisionInput(version=copy["version"], criterion_id="C1",
                               region_id="R1", points="1", motive="Une seule solution est donnée."))["copy"]
    evidence = {"criterion_id": "C1", "question": "Q1", "region_id": "R1", "quote": "x = 2"}
    output = {"copy_id": str(copy_id), "annotations": [{**evidence, "text": "Donne aussi la seconde solution."}],
              "appreciation": {"text": "Le carré est isolé.", "evidence": [evidence]},
              "summary": {"text": "Une solution est visible.", "evidence": [evidence]}}
    calls = []

    def reply(request):
        assert request.method == "POST" and str(request.url) == "https://api.openai.com/v1/responses"
        calls.append(request)
        return httpx.Response(200, json=response(output))

    transport(monkeypatch, providers, reply)
    options = {"provider": "openai", "model": model, "kind": "feedback", "estimate": "0.10"}
    routes = {
        "copie": (f"/api/v1/copies/{copy_id}/jobs", {**options, "version": copy["version"]}),
        "lot": (f"/api/v1/assessments/{copy['assessment_id']}/jobs", {**options, "entries": [
            {"copy_id": copy_id, "version": copy["version"]}]}),
    }
    return store, routes, calls


def preflight(client, route, *, maximum_sends=None):
    path, body = route
    preview = client.post(path + "/preview", json=body)
    assert preview.status_code == 200, preview.text
    quote = preview.json()
    assert not quote["send_blocker"], quote["send_blocker"]
    if maximum_sends is not None:
        assert quote["maximum_sends"] == maximum_sends
        if not maximum_sends:
            assert quote["cost_estimate"] == "0"
    seal = {k: quote[k] for k in ("preview_token", "preview_nonce") if k in quote}
    return path, {**body, **seal, "account_stamp": quote["account"]["stamp"]}


def confirm(client, authorized):
    path, body = authorized
    accepted = client.post(path, json=body)
    assert accepted.status_code == 202, accepted.text
    result = accepted.json()
    return result["jobs"][0] if "jobs" in result else result


@pytest.mark.parametrize("first,second", [("copie", "copie"), ("lot", "copie"), ("copie", "lot"), ("lot", "lot")])
@pytest.mark.parametrize("simultaneous", [True, False])
def test_two_authorizations_share_one_feedback_job(draft, first, second, simultaneous):
    store, routes, calls = draft
    with browser(store) as client:
        first_send = preflight(client, routes[first])
        if simultaneous:
            second_send = preflight(client, routes[second])
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = list(pool.map(lambda send: confirm(client, send), (first_send, second_send)))
        else:
            jobs = [confirm(client, first_send)]
            second_send = preflight(client, routes[second], maximum_sends=0)
            jobs.append(confirm(client, second_send))
        assert jobs[0]["id"] == jobs[1]["id"]
        with store.transaction() as conn:
            assert budget(conn)["reserved"] == "0.1"

        def worker_claim():
            with store.transaction(write=True) as conn:
                return claim(conn)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(worker_claim) for _ in range(2)]
            claimed, = [job for attempt in attempts if (job := attempt.result()) is not None]
        assert claimed["id"] == jobs[0]["id"]
        process(store, claimed)
        assert len(calls) == 1
        for authorization in (first_send, second_send):
            result = confirm(client, authorization)
            assert result["id"] == claimed["id"] and result["state"] == "awaiting_review"
        with store.transaction() as conn:
            assert budget(conn)["used"] == "0.1" and budget(conn)["reserved"] == "0"


def test_remaining_authorization_cannot_send_after_interruption_or_budget_change(draft, monkeypatch, providers):
    store, routes, calls = draft

    def interrupted(request):
        calls.append(request)
        raise httpx.ReadTimeout("interruption fictive après départ")

    transport(monkeypatch, providers, interrupted)
    with browser(store) as client:
        authorized = preflight(client, routes["copie"])
        other = preflight(client, routes["lot"])
        accepted = confirm(client, authorized)
        with store.transaction(write=True) as conn:
            job = claim(conn)
            set_budget(conn, "0.20", api_explicit=True)
        assert client.post(other[0], json=other[1]).status_code == 409
        process(store, job)
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
            assert claim(conn) is None and budget(conn)["unknown"] == "0.1"
        replay = confirm(client, authorized)
        assert replay["id"] == accepted["id"] and replay["state"] == "outcome_unknown"
        assert client.post(other[0], json=other[1]).status_code == 409 and len(calls) == 1
        new = confirm(client, preflight(client, routes["lot"], maximum_sends=1))
        assert new["id"] != accepted["id"] and new["state"] == "queued"
        assert len(calls) == 1


@pytest.mark.parametrize("kind", ["copie", "lot"])
def test_zero_send_preview_cannot_replace_cancelled_draft(draft, kind):
    store, routes, calls = draft
    with browser(store) as client:
        job = confirm(client, preflight(client, routes["copie"]))
        no_send = preflight(client, routes[kind], maximum_sends=0)
        cancelled = client.post(f"/api/v1/jobs/{job['id']}/control", json={"action": "cancel"})
        assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
        assert client.post(no_send[0], json=no_send[1]).status_code == 409
        with store.transaction(write=True) as conn:
            assert claim(conn) is None and budget(conn)["reserved"] == "0"
        assert not calls


def test_new_evidence_requires_new_preflight_and_does_not_reuse_older_draft(draft):
    store, routes, calls = draft
    route, body = routes["copie"]
    copy_id = routes["lot"][1]["entries"][0]["copy_id"]
    with store.transaction(write=True) as conn:
        set_budget(conn, "0.20", api_explicit=True)
    with browser(store) as client:
        accepted = confirm(client, preflight(client, routes["copie"]))
        stale = preflight(client, routes["copie"], maximum_sends=0)
        with store.transaction(write=True) as conn:
            updated = record_decision(conn, copy_id, DecisionInput(
                version=body["version"], criterion_id="C1", points="1.5", region_id="R1",
                motive="Crédit partiel après relecture."))["copy"]
        assert client.post(stale[0], json=stale[1]).status_code == 409
        changed = (route, {**body, "version": updated["version"]})
        next_job = confirm(client, preflight(client, changed, maximum_sends=1))
        assert accepted["id"] != next_job["id"]
        with store.transaction(write=True) as conn:
            first = claim(conn)
        process(store, first)
        assert not calls
        assert client.get(f"/api/v1/jobs/{accepted['id']}").json()["state"] == "failed"


@pytest.mark.parametrize("review", [False, True])
def test_feedback_from_previous_release_keeps_its_authorization(draft, review):
    from atelier.jobs import fingerprint
    from atelier.store import dump, load

    store, routes, calls = draft
    with browser(store) as client:
        job = confirm(client, preflight(client, routes["copie"]))
        with store.transaction(write=True) as conn:
            row = conn.execute("SELECT * FROM job WHERE id=?", (job["id"],)).fetchone()
            entry = load(row["payload"])
            del entry["plan"]["request_sha256"]
            previous = fingerprint(row["kind"], row["target"], entry, row["provider"], row["model"])
            conn.execute("UPDATE job SET payload=?,fingerprint=? WHERE id=?", (dump(entry), previous, row["id"]))
            if review:
                claimed = claim(conn)
        if review:
            process(store, claimed)
        recovered = confirm(client, preflight(client, routes["lot"], maximum_sends=0))
        assert recovered["id"] == job["id"]
        assert recovered["state"] == ("awaiting_review" if review else "queued")
        assert len(calls) == int(review)


def test_same_claim_processed_concurrently_preserves_the_first_workers_receipt(draft, monkeypatch, providers):
    from concurrent.futures import FIRST_COMPLETED, wait
    from threading import Barrier, Event

    store, routes, calls = draft
    both_prepared = Barrier(2)
    allow_reply = Event()
    mock_client = providers._http_client

    def simulate_workers():
        client = mock_client()
        client.event_hooks["request"].append(lambda _: allow_reply.wait(timeout=15))
        both_prepared.wait(timeout=10)
        return client

    with browser(store) as client:
        job = confirm(client, preflight(client, routes["copie"]))
        with store.transaction(write=True) as conn:
            claimed = claim(conn)
        monkeypatch.setattr(providers, "_http_client", simulate_workers)
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers = [pool.submit(process, store, claimed) for _ in range(2)]
            finished, _ = wait(workers, timeout=10, return_when=FIRST_COMPLETED)
            allow_reply.set()
            assert len(finished) == 1
            for worker in workers:
                worker.result()
        result = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert len(calls) == 1
        assert result["state"] == "awaiting_review" and result["result"]["response_id"]
        with store.transaction() as conn:
            assert budget(conn)["used"] == "0.1" and budget(conn)["reserved"] == "0"
