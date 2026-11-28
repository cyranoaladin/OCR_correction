import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from atelier import operations
from atelier.assessment_routes import update_rubric
from atelier.copies import CopyPatch, current, patch_copy
from atelier.grading import RubricInput
from atelier.jobs import budget, claim, transition
from atelier.worker import process
from test_daily_api_preflight import ready, selection
from test_feedback_single_send import confirm, preflight
from test_providers import providers, transport
from test_receipts import browser


@pytest.fixture
def two_questions(ready, monkeypatch):
    store, original, page = ready
    monkeypatch.setattr(operations, "provider_status", lambda _: {"openai": {"qualified": {
        "modele-fictif": {"read": True, "grade": True, "verify": True}}}})
    with store.transaction(write=True) as conn:
        assessment = current(conn, original["id"])["assessment"]
        update_rubric(conn, assessment["id"], RubricInput(
            version=assessment["version"], subject=assessment["subject"], reference=assessment["reference"],
            rubric=[*assessment["rubric"], {"id": "C2", "question": "Q2", "max": "1", "label": "Deuxième calcul"}]))
        copy = current(conn, original["id"])["copy"]
        copy = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], regions=[
            {"id": "R1", "page_id": page, "box": [.1, .1, .4, .1], "question": "Q1", "text": "x=2", "validated": True},
            {"id": "R2", "page_id": page, "box": [.1, .3, .4, .1], "question": "Q2", "text": "y=3", "validated": True},
        ]))["copy"]
    return store, copy


def routes(copy, kind, question="Q1"):
    options = selection(kind)
    if kind != "read":
        options["question"] = question
    if kind == "verify":
        options["verification_reason"] = "unknown_method"
    return ((f"/api/v1/copies/{copy['id']}/jobs", {**options, "version": copy["version"]}),
            (f"/api/v1/assessments/{copy['assessment_id']}/jobs",
             {**options, "entries": [{"copy_id": copy["id"], "version": copy["version"]}]}))


@pytest.mark.parametrize("kind", ["read", "grade", "verify"])
@pytest.mark.parametrize("concurrent", [True, False])
def test_active_assistance_crosses_single_and_batch_authorizations_once(two_questions, providers, monkeypatch, kind, concurrent):
    store, copy = two_questions
    individual, batch = routes(copy, kind)
    calls = []

    def interrupted(request):
        assert request.method == "POST" and request.url.path == "/v1/responses"
        calls.append(request)
        raise httpx.ReadTimeout("retour fictif interrompu")

    transport(monkeypatch, providers, interrupted)
    with browser(store) as client:
        first = preflight(client, individual)
        if concurrent:
            second = preflight(client, batch)
            with ThreadPoolExecutor(max_workers=2) as pool:
                left, right = pool.map(lambda value: confirm(client, value), (first, second))
        else:
            left = confirm(client, first)
            second = preflight(client, batch, maximum_sends=0)
            right = confirm(client, second)
        assert left["id"] == right["id"]
        with store.transaction() as conn:
            assert budget(conn)["reserved"] == "0.05"

        def worker():
            with store.transaction(write=True) as conn:
                job = claim(conn)
            if job:
                process(store, job)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            for future in futures:
                future.result()
        assert len(calls) == 1
        assert confirm(client, first)["state"] == confirm(client, second)["state"] == "outcome_unknown"
        with store.transaction(write=True) as conn:
            assert claim(conn) is None and budget(conn)["unknown"] == "0.05"


@pytest.mark.parametrize("kind", ["grade", "verify"])
def test_different_question_is_a_new_authorization(two_questions, providers, monkeypatch, kind):
    store, copy = two_questions
    questions = []

    def rejected(request):
        body = json.loads(request.content)
        context = json.loads(body["input"][0]["content"][0]["text"])
        questions.append([row["question"] for row in context["criteria"]])
        return httpx.Response(400, json={"error": {"code": "fixture"}})

    transport(monkeypatch, providers, rejected)
    with browser(store) as client:
        one, _ = routes(copy, kind, "Q1")
        _, two = routes(copy, kind, "Q2")
        stale = preflight(client, two)
        first = confirm(client, preflight(client, one))
        assert client.post(stale[0], json=stale[1]).status_code == 409
        second = confirm(client, preflight(client, two, maximum_sends=1))
        assert first["id"] != second["id"]
        with store.transaction() as conn:
            assert budget(conn)["reserved"] == "0.1"
        for expected in (first, second):
            with store.transaction(write=True) as conn:
                claimed = claim(conn)
            assert claimed["id"] == expected["id"]
            process(store, claimed)
        assert questions == [["Q1"], ["Q2"]]


@pytest.mark.parametrize("kind", ["read", "grade", "verify"])
def test_completed_assistance_does_not_replace_a_new_authorization(two_questions, kind):
    store, copy = two_questions
    with browser(store) as client:
        individual, batch = routes(copy, kind)
        first = confirm(client, preflight(client, batch))
        with store.transaction(write=True) as conn:
            transition(conn, first["id"], "awaiting_review")
        second = confirm(client, preflight(client, individual, maximum_sends=1))
        assert first["id"] != second["id"]

@pytest.mark.parametrize("change", ["model", "project"])
def test_active_job_cannot_authorize_another_model_or_project(two_questions, providers, monkeypatch, change):
    store, copy = two_questions
    individual, _ = routes(copy, "grade")
    path, body = individual
    with browser(store) as client:
        original = confirm(client, preflight(client, individual))
        sealed = preflight(client, individual, maximum_sends=0)
        if change == "model":
            new_model = "autre-modele-fictif"
            monkeypatch.setattr(operations, "provider_status", lambda _: {"openai": {"qualified": {
                new_model: {"grade": True}, body["model"]: {"grade": True}}}})
            body = {**body, "model": new_model}
            stale = {**sealed[1], "model": new_model}
        else:
            providers.configure_provider(store.config, {"api_key": "autre-cle-fictive", "project": "proj_autre_fictif"})
            stale = sealed[1]
        assert client.post(path, json=stale).status_code == 409
        another = confirm(client, preflight(client, (path, body), maximum_sends=1))
        assert original["id"] != another["id"]
