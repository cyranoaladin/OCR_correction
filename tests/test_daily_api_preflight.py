import base64
import hashlib
import json
from io import BytesIO

import httpx
import pytest
from PIL import Image

from atelier import operations
from atelier.copies import CopyInput, CopyPatch, create_copy, current, patch_copy
from atelier.jobs import budget, claim, recover, set_budget
from atelier.store import dump, load, one

from test_assisted_workflow import assigned_copy
from test_providers import providers, response as provider_response, transport
from test_receipts import browser


@pytest.fixture
def ready(tmp_path, monkeypatch, providers):
    store, copy_id, page_id = assigned_copy(tmp_path)
    providers.configure_provider(store.config, {"api_key": "cle-fictive-prevol", "project": "proj_fictif"})
    monkeypatch.setattr(operations, "provider_status", lambda _: {
        "openai": {"qualified": {"modele-fictif": {"read": True, "grade": True, "feedback": True}}}
    })
    with store.transaction(write=True) as conn:
        set_budget(conn, "1")
        copy = patch_copy(conn, copy_id, CopyPatch(version=1, masks=[
            {"page_id": page_id, "approved": True, "boxes": []},
        ]))["copy"]
    return store, copy, page_id


def selection(kind="read"):
    return {"provider": "openai", "model": "modele-fictif", "kind": kind, "estimate": "0.05"}


def test_visual_grade_prices_and_sends_only_sealed_masked_crop(ready, monkeypatch, providers):
    from atelier.worker import process

    store, copy, page = ready
    model = "gpt-6-astra"
    capabilities = {"grade": True}
    monkeypatch.setattr(operations, "provider_status", lambda _: {"openai": {"qualified": {model: capabilities}}})
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], masks=[
            {"page_id": page, "approved": True, "boxes": [[.1, .1, .2, .2]]},
        ], regions=[{"id": "TRACE", "page_id": page, "box": [.1, .1, .4, .4], "question": "Q1",
                     "kind": "figure", "text": "", "validated": True}]))["copy"]
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    body = {**selection("grade"), "model": model, "estimate": "0.50", "version": copy["version"]}
    with browser(store) as client:
        quote = client.post(endpoint + "/preview", json=body).json()
        assert quote["pages"] == 1 and "vision" in quote["send_blocker"].lower()
        send = {**body, "preview_token": quote["preview_token"], "account_stamp": quote["account"]["stamp"]}
        assert client.post(endpoint, json=send).status_code == 409
        capabilities["read"] = True
        quote = client.post(endpoint + "/preview", json=body).json()
        item, = quote["planned"]
        visual, = item["visual_evidence"]
        assert visual == {"region_id": "TRACE", "page_id": str(page), "image_index": 1, "box": [.1, .1, .4, .4]}
        assert not quote["send_blocker"] and item["pricing"]["cost_usd"] is not None
        expected_size, = item["pricing"]["assumptions"]["image_sizes"]
        calls = []

        def simulated(request):
            items = json.loads(request.content)["input"][0]["content"]
            context = json.loads(items[0]["text"])
            assert context["visual_evidence"][0]["region_id"] == "TRACE"
            jpeg = base64.b64decode(items[1]["image_url"].split(",", 1)[1])
            with Image.open(BytesIO(jpeg)) as image:
                assert list(image.size) == expected_size
                assert image.getpixel((10, 10)) == (0, 0, 0)
                assert not image.getexif()
            calls.append(len(items))
            return httpx.Response(200, json=provider_response({"proposals": [{
                "criterion_id": "C1", "region_id": "TRACE", "points": "1", "quote": None,
                "observation": "Le croquis montre une démarche partielle.", "contradiction": False,
            }]}))

        transport(monkeypatch, providers, simulated)
        accepted = client.post(endpoint, json={**send, "preview_token": quote["preview_token"]})
        assert accepted.status_code == 202, accepted.text
        with store.transaction(write=True) as conn:
            queued = claim(conn)
        process(store, queued)
        assert calls == [2]
        result = client.get(f"/api/v1/jobs/{queued['id']}").json()
        assert result["state"] == "awaiting_review", result["error"]
        assert result["result"]["image_hashes"]


def test_unmasked_visual_waits_for_review_without_blocking_independent_text(ready):
    from atelier.assessment_routes import update_rubric
    from atelier.grading import RubricInput

    store, copy, page = ready
    with store.transaction(write=True) as conn:
        assessment = current(conn, copy["id"])["assessment"]
        update_rubric(conn, assessment["id"], RubricInput(version=assessment["version"], subject=assessment["subject"],
                                                      reference=assessment["reference"], rubric=[
            {"id": "C1", "question": "Q1", "max": "1", "label": "Construction"},
            {"id": "C2", "question": "Q2", "max": "1", "label": "Calcul indépendant"},
            {"id": "C3", "question": "Q3", "max": "1", "label": "Lecture de la figure", "dependencies": ["C1"]},
        ]))
        copy = current(conn, copy["id"])["copy"]
        copy = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], masks=[
            {"page_id": page, "approved": False, "boxes": []},
        ], regions=[
            {"id": "TRACE", "page_id": page, "box": [.1, .1, .4, .4], "question": "Q1", "kind": "figure",
             "text": "", "validated": True},
            {"id": "CALCUL", "page_id": page, "box": [.1, .6, .4, .1], "question": "Q2", "text": "x = 4",
             "validated": True},
        ]))["copy"]
    endpoint = f"/api/v1/copies/{copy['id']}/jobs/preview"
    payload = {**selection("grade"), "version": copy["version"]}
    with browser(store) as client:
        preview = client.post(endpoint, json=payload)
        assert preview.status_code == 200, preview.text
        quote = preview.json()
        item, = quote["planned"]
        assert quote["pages"] == 0 and not quote["send_blocker"]
        assert item["criteria"] == ["C2"] and item["region_ids"] == ["CALCUL"]
        assert item["visual_review_criteria"] == ["C1", "C3"]
        focused = client.post(endpoint, json={**payload, "question": "Q3"})
        assert focused.status_code == 409 and "masquage" in focused.json()["detail"]


def test_openai_job_requires_preflight_even_without_chatgpt_trial(ready):
    store, copy, _ = ready
    with browser(store) as client:
        individual = client.post(f"/api/v1/copies/{copy['id']}/jobs", json={
            **selection(), "version": copy["version"],
        })
        batch = client.post(f"/api/v1/assessments/{copy['assessment_id']}/jobs", json={
            **selection(), "entries": [{"copy_id": copy["id"], "version": copy["version"]}],
        })
    assert individual.status_code == batch.status_code == 409
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0


def test_api_batch_seals_budget_and_exact_scope_and_records_single_send(ready):
    store, copy, page_id = ready
    with store.transaction(write=True) as conn:
        excluded = create_copy(conn, copy["assessment_id"], CopyInput())
        omitted = create_copy(conn, copy["assessment_id"], CopyInput())
    endpoint = f"/api/v1/assessments/{copy['assessment_id']}/jobs"
    body = {**selection(), "entries": [
        {"copy_id": copy["id"], "version": copy["version"]},
        {"copy_id": excluded["id"], "version": excluded["version"]},
    ]}
    with browser(store) as client:
        response = client.post(endpoint + "/preview", json=body)
        assert response.status_code == 200, response.text
        quote = response.json()
        assert quote["scope"]["assessment"]["id"] == copy["assessment_id"]
        assert quote["scope"]["workspace"]["id"]
        assert quote["budget"]["limit"] == "1" and quote["budget"]["reserved"] == "0"
        row, = quote["planned"]
        assert row["copy_id"] == copy["id"] and row["page_ids"] == [str(page_id)]
        assert row["region_ids"] == [] and row["copy_version"] == copy["version"]
        assert quote["maximum_sends"] == 1
        assert {item["copy_id"] for item in quote["excluded"]} == {excluded["id"], omitted["id"]}
        send = {**body, "account_stamp": quote["account"]["stamp"], "preview_token": quote["preview_token"],
                "preview_nonce": quote["preview_nonce"]}
        swapped = [{**body["entries"][0]}, {"copy_id": omitted["id"], "version": omitted["version"]}]
        assert client.post(endpoint, json={**send, "entries": swapped}).status_code == 409
        with store.transaction(write=True) as conn:
            set_budget(conn, "2", api_explicit=True)
        assert client.post(endpoint, json=send).status_code == 409
        quote = client.post(endpoint + "/preview", json=body).json()
        send.update(preview_token=quote["preview_token"], preview_nonce=quote["preview_nonce"])
    with browser(store) as restarted:
        accepted = restarted.post(endpoint, json=send)
        assert accepted.status_code == 202, accepted.text
        job, = accepted.json()["jobs"]
        with store.transaction(write=True) as conn:
            claimed = claim(conn)
            assert claimed["id"] == job["id"] and load(claimed["payload"])["single_send"]
            conn.execute("UPDATE job SET sent=1 WHERE id=?", (job["id"],))
            recover(conn, all_running=True)
            assert claim(conn) is None
        repeated = restarted.post(endpoint, json=send)
        assert repeated.json()["jobs"][0]["state"] == "outcome_unknown"
        assert restarted.post(f"/api/v1/jobs/{job['id']}/control", json={"action": "retry"}).status_code == 409
    with store.transaction() as conn:
        assert budget(conn)["used"] == "0.05"


def test_api_copy_requires_confirmed_variant_for_correction(ready):
    store, copy, page = ready
    with store.transaction(write=True) as conn:
        copy = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], regions=[
            {"id": "R1", "page_id": page, "box": [.1, .1, .5, .1], "question": "Q1",
             "text": "x² = 4", "validated": True},
        ]))["copy"]
        row = one(conn, "SELECT data FROM submission WHERE id=?", (copy["id"],))
        conn.execute("UPDATE submission SET data=? WHERE id=?",
                     (dump({**load(row["data"]), "variant_needs_review": True}), copy["id"]))
        assert current(conn, copy["id"])["copy"]["variant_needs_review"]
    with browser(store) as client:
        response = client.post(f"/api/v1/copies/{copy['id']}/jobs/preview", json={
            **selection("grade"), "version": copy["version"],
        })
        assert response.status_code == 409
        assert "variante" in response.json()["detail"].lower()


def test_api_single_job_requires_issued_preflight_and_replays_after_copy_changes(ready):
    store, copy, _ = ready
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    body = {**selection(), "version": copy["version"]}
    with browser(store) as client:
        quote = client.post(endpoint + "/preview", json=body).json()
        unsigned = hashlib.sha256(dump([
            copy["id"], body["provider"], body["model"], body["estimate"], quote["account"]["stamp"],
            quote["payload"],
        ]).encode()).hexdigest()
        assert client.post(endpoint, json={**body, "account_stamp": quote["account"]["stamp"],
                                           "preview_token": unsigned}).status_code == 409
        send = {**body, "account_stamp": quote["account"]["stamp"], "preview_token": quote["preview_token"]}
        accepted = client.post(endpoint, json=send)
        assert accepted.status_code == 202, accepted.text
        job = accepted.json()
        patched = client.patch(f"/api/v1/copies/{copy['id']}", json={
            "version": copy["version"], "feedback": "Relu après le prévol.",
        })
        assert patched.status_code == 200
    with browser(store) as restarted:
        replay = restarted.post(endpoint, json=send)
        assert replay.status_code == 202, replay.text
        assert replay.json()["id"] == job["id"]


def test_api_preflight_quotes_and_enforces_known_tariff(ready, monkeypatch):
    store, copy, _ = ready
    model = "gpt-6-astra"
    monkeypatch.setattr(operations, "provider_status", lambda _: {
        "openai": {"qualified": {model: {"read": True}}}
    })
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    body = {**selection(), "version": copy["version"], "model": model, "estimate": "0.01"}
    with browser(store) as client:
        response = client.post(endpoint + "/preview", json=body)
        assert response.status_code == 200, response.text
        quote = response.json()
        pricing = quote["planned"][0]["pricing"]
        assert pricing["source"] and pricing["cost_usd"] == quote["cost_estimate"]
        assert quote["send_blocker"] == "Le montant prévu par opération doit couvrir son coût estimé."
        assert client.post(endpoint, json={**body, "account_stamp": quote["account"]["stamp"],
                                           "preview_token": quote["preview_token"]}).status_code == 409
        body["estimate"] = "1"
        quote = client.post(endpoint + "/preview", json=body).json()
        accepted = client.post(endpoint, json={**body, "account_stamp": quote["account"]["stamp"],
                                              "preview_token": quote["preview_token"]})
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["pricing"] == pricing


def test_discarded_server_preflight_cannot_authorize_an_api_request(ready):
    store, copy, _ = ready
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    body = {**selection(), "version": copy["version"]}
    with browser(store) as client:
        quote = client.post(endpoint + "/preview", json=body).json()
        with store.transaction(write=True) as conn:
            conn.execute("DELETE FROM settings WHERE key='openai.preflights'")
        rejected = client.post(endpoint, json={**body, "account_stamp": quote["account"]["stamp"],
                                              "preview_token": quote["preview_token"]})
        assert rejected.status_code == 409, rejected.text


@pytest.mark.parametrize("kind", ["read", "grade"])
@pytest.mark.parametrize("moment", ["unchanged", "before_confirm", "before_send"])
def test_preflight_binds_exact_prompt(ready, monkeypatch, tmp_path, kind, moment):
    from atelier import provider_payload, providers
    from atelier.worker import process

    store, copy, page = ready
    if kind == "grade":
        with store.transaction(write=True) as conn:
            copy = patch_copy(conn, copy["id"], CopyPatch(version=copy["version"], regions=[
                {"id": "R1", "page_id": page, "box": [.1, .1, .5, .1], "question": "Q1",
                 "text": "x = 2", "validated": True}]))["copy"]
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    fields = {**selection(kind), "version": copy["version"]}
    if kind == "grade":
        fields["question"] = "Q1"
    sent = []

    def observe(request):
        sent.append(request)
        return httpx.Response(400, json={"error": {"code": "fixture"}})

    transport(monkeypatch, providers, observe)

    def change_prompt():
        name = f"{kind}-v{provider_payload.PROMPT_FILES[kind]}.txt"
        original = (provider_payload.PROMPTS / name).read_text()
        changed = original.replace("la ", "LA ", 1)
        assert original != changed and len(original.encode()) == len(changed.encode())
        folder = tmp_path / "prompts"
        folder.mkdir()
        (folder / name).write_text(changed)
        monkeypatch.setattr(provider_payload, "PROMPTS", folder)

    with browser(store) as client:
        client.get("/")
        preview = client.post(endpoint + "/preview", json=fields)
        assert preview.status_code == 200
        quote = preview.json()
        if moment == "before_confirm":
            change_prompt()
        response = client.post(endpoint, json={**fields, "account_stamp": quote["account"]["stamp"],
                                                "preview_token": quote["preview_token"]})
        if moment == "before_confirm":
            assert response.status_code == 409
            with store.transaction() as conn:
                assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0
                assert budget(conn)["reserved"] == "0"
            assert not sent
            return
        assert response.status_code == 202
        if moment == "before_send":
            change_prompt()
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        assert len(sent) == (1 if moment == "unchanged" else 0)


def test_changed_scan_bytes_refuse_confirmation(ready):
    store, copy, _ = ready
    endpoint = f"/api/v1/copies/{copy['id']}/jobs"
    fields = {**selection(), "version": copy["version"]}
    with browser(store) as client:
        client.get("/")
        quote = client.post(endpoint + "/preview", json=fields).json()
        with store.transaction() as conn:
            page, = current(conn, copy["id"])["pages"]
        (store.blobs / page["digest"]).write_bytes(b"scan fictif remplace")
        response = client.post(endpoint, json={**fields, "account_stamp": quote["account"]["stamp"],
                                               "preview_token": quote["preview_token"]})
        assert response.status_code == 409
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"
        assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0


def test_repeated_preflight_renders_the_scan_once_and_send_checks_again(ready, providers, monkeypatch):
    from atelier import assistance
    from atelier.worker import process

    store, copy, _ = ready
    render = assistance.masked_page
    renders = []
    posts = []

    def observed(source, boxes, **options):
        renders.append(len(source))
        return render(source, boxes, **options)

    def receive(request):
        posts.append(request)
        return httpx.Response(400, json={"error": {"code": "fixture"}})

    monkeypatch.setattr(assistance, "masked_page", observed)
    transport(monkeypatch, providers, receive)
    path = f"/api/v1/copies/{copy['id']}/jobs"
    fields = {**selection(), "version": copy["version"]}
    with browser(store) as client:
        for _ in range(2):
            preview = client.post(path + "/preview", json=fields)
            assert preview.status_code == 200, preview.text
        quote = preview.json()
        confirmation = client.post(path, json={**fields, "account_stamp": quote["account"]["stamp"],
                                             "preview_token": quote["preview_token"]})
        assert confirmation.status_code == 202, confirmation.text
        assert len(renders) == 1 and not posts
    with store.transaction(write=True) as conn:
        job = claim(conn)
    process(store, job)
    assert len(renders) == 2 and len(posts) == 1


def test_warm_preflight_rechecks_image_preparation_limits(ready, monkeypatch):
    store, copy, _ = ready
    path = f"/api/v1/copies/{copy['id']}/jobs"
    fields = {**selection(), "version": copy["version"]}
    with browser(store) as client:
        preview = client.post(path + "/preview", json=fields)
        assert preview.status_code == 200, preview.text
        quote = preview.json()
        monkeypatch.setenv("ATELIER_PAGE_PIXELS", "100")
        changed_preview = client.post(path + "/preview", json=fields)
        assert changed_preview.status_code == 409, changed_preview.text
        confirmation = client.post(path, json={**fields, "account_stamp": quote["account"]["stamp"],
                                             "preview_token": quote["preview_token"]})
        assert confirmation.status_code == 409, confirmation.text
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == "0"


def test_worker_refuses_different_render_after_warm_preflight(ready, monkeypatch, providers):
    from atelier import assistance
    from atelier.worker import process

    store, copy, _ = ready
    path = f"/api/v1/copies/{copy['id']}/jobs"
    fields = {**selection(), "version": copy["version"]}
    calls = []

    def observe(request):
        calls.append(request)
        return httpx.Response(400, json={"error": {"code": "fixture"}})

    transport(monkeypatch, providers, observe)
    with browser(store) as client:
        preview = client.post(path + "/preview", json=fields).json()
        accepted = client.post(path, json={**fields, "account_stamp": preview["account"]["stamp"],
                                           "preview_token": preview["preview_token"]})
        assert accepted.status_code == 202, accepted.text
        render = assistance.masked_page

        def different_render(*args, **kwargs):
            image = render(*args, **kwargs)
            return image[:-2] + b"\x00" + image[-2:]

        monkeypatch.setattr(assistance, "masked_page", different_render)
        with store.transaction(write=True) as conn:
            job = claim(conn)
        process(store, job)
        finished = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert finished["state"] == "failed" and "requête a changé" in finished["error"]
    with store.transaction() as conn:
        assert budget(conn)["reserved"] == budget(conn)["used"] == "0"
    assert not calls
