import json

import httpx
from fastapi.testclient import TestClient

from atelier.api import create_app
from atelier.jobs import claim
from atelier.worker import process
from test_providers import providers


def test_fixture_preparation_imports_printed_images_without_reference_or_budget(tmp_path, monkeypatch):
    from atelier import qualification_cli as cli

    root = tmp_path / "isolated"
    output = tmp_path / "evidence"
    app = create_app(root)
    store = app.state.store
    with TestClient(app, base_url="http://127.0.0.1:8765",
                    headers={"X-Atelier": "1"}) as client:
        def run_import(*_args, **_kwargs):
            with store.transaction(write=True) as db:
                job = claim(db)
            assert job["kind"] == "import"
            process(store, job)

        monkeypatch.setattr(cli, "wait_import", run_import)
        run = cli.prepare(client, output)
        oracle = json.loads((output / "oracle.json").read_text())
        assert run["support"] == "texte imprimé synthétique"
        assert [case["kind"] for case in run["copies"]] == ["math", "python"]
        assert oracle["math"]["literal"] == "x² − 4 = 0\nx² = 4\nx = 2 ou x = −2"
        for case in run["copies"]:
            copy_id = case["copy_id"]
            page_id = case["page_id"]
            detail = client.get(f"/api/v1/copies/{copy_id}").json()
            assert detail["copy"]["regions"] == []
            assert detail["copy"]["masks"] == []
            assert detail["copy"]["page_ids"] == [page_id]
            assert detail["assessment"]["reference"] == oracle[case["kind"]]["reference"]
            assert detail["pages"][0]["original_digest"] == case["source_sha256"]
            assert client.get(f"/api/v1/pages/{page_id}/image").status_code == 200
        assert client.get("/api/v1/providers").json()["budget"]["limit"] == "0"


def test_fixture_trace_uses_injected_transport_and_matches_all_local_exports(tmp_path, monkeypatch, providers):
    from atelier import qualification_cli as cli
    from test_providers import response, transport

    app = create_app(tmp_path / "isolated")
    store = app.state.store
    output = tmp_path / "capture"

    def process_next():
        with store.transaction(write=True) as db:
            job = claim(db)
        process(store, job)

    with TestClient(app, base_url="http://127.0.0.1:8765",
                    headers={"X-Atelier": "1"}) as client:
        monkeypatch.setattr(cli, "wait_import", lambda *_: process_next())
        preparation = cli.prepare(client, output)
        case = preparation["copies"][0]
        root = f"/copies/{case['copy_id']}"
        literal = cli.CASES["math"]["literal"]
        approved = cli.call(client, "PATCH", root, json={
            "version": case["initial_copy_version"],
            "masks": [{"page_id": case["page_id"], "approved": True, "boxes": []}],
        }).json()["copy"]

        def handler(req):
            body = json.loads(req.content)
            content = body["input"][0]["content"]
            assert req.headers["Authorization"] == "Bearer test-key"
            payload = json.loads(content[0]["text"])
            if len(content) > 1:
                assert set(payload) == cli.READ_FIELDS
                assert payload["page_ids"] == [str(case["page_id"])]
                assert content[1]["image_url"].startswith("data:image/jpeg;base64,")
                result = {"regions": [{"page_id": str(case["page_id"]), "box": [.05, .2, .6, .55],
                    "kind": "formula", "text": literal, "presentation": None, "question": "Q1",
                    "issue": None, "impact": 0, "alternatives": [], "crossed_out": False,
                    "margin": False, "continued": False}]}
                request_id = "req_fixture_read"
            else:
                assert "Factoriser" in payload["reference"]
                region = payload["regions"][0]
                assert region["text"] == literal
                result = {"proposals": [
                    {"criterion_id": identifier, "points": "1", "quote": quote, "region_id": region["id"],
                     "observation": "Raisonnement cohérent.", "contradiction": False}
                    for identifier, quote in (("M1", "x² = 4"), ("M2", "x = 2 ou x = −2"))
                ]}
                request_id = "req_fixture_grade"
            return httpx.Response(200, json=response(result), headers={"x-request-id": request_id})

        cli.call(client, "PUT", "/providers", json={"api_key": "test-key"})
        version = cli.get(client, "/providers")["budget"]["version"]
        cli.call(client, "PUT", "/budget", json={"limit": "0.20", "version": version})
        transport(monkeypatch, providers, handler)
        model = "fixture-test"
        # Le catalogue simulé de cet essai ne valide jamais une capacité distante réelle.
        from atelier.provider_storage import save_record
        from atelier.provider_payload import PROMPT_VERSION, SCHEMA_VERSION

        identity = providers.provider_identity(store.config, "openai")
        fake_qualification = {"prompt_version": PROMPT_VERSION, "schema_version": SCHEMA_VERSION}
        save_record(store.config, providers.QUALIFICATIONS, {identity: {model: {
            "read": fake_qualification, "grade": fake_qualification,
        }}})
        plan = cli.check_read_preview(client, case, "openai", model, "0.05")
        cli.put_json(output / "avant-envoi-math.json", plan)
        configuration = {"provider": "openai", "model": model, "estimate": "0.05"}

        def request_previewed(kind, version):
            body = {**configuration, "kind": kind, "version": version}
            preview = cli.call(client, "POST", root + "/jobs/preview", json=body).json()
            assert not preview["send_blocker"]
            return cli.call(client, "POST", root + "/jobs", json={**body,
                "preview_token": preview["preview_token"], "account_stamp": preview["account"]["stamp"],
            }).json()

        read = request_previewed("read", approved["version"])
        process_next()
        read_copy = cli.get(client, root)["copy"]
        region = read_copy["regions"][0]
        reviewed = cli.call(client, "PATCH", root, json={
            "version": read_copy["version"], "regions": [{**region, "validated": True}],
        }).json()["copy"]
        grade = request_previewed("grade", reviewed["version"])
        process_next()
        version = cli.get(client, root)["copy"]["version"]
        for criterion_id in ("M1", "M2"):
            decision = cli.call(client, "POST", root + "/decisions", json={
                "version": version, "criterion_id": criterion_id, "region_id": region["id"],
                "points": "1", "motive": "Justification vérifiée.",
            }).json()
            version = decision["copy"]["version"] if "copy" in decision else decision["version"]
        commented = cli.call(client, "PATCH", root, json={
            "version": version, "feedback": "Méthode alternative valide.",
            "annotations": [{"id": "A1", "region_id": region["id"], "text": "Deux solutions apparaissent.",
                             "criterion_id": "M2"}],
        }).json()["copy"]
        cli.call(client, "POST", root + "/finalize", json={"version": commented["version"]})
        evidence = cli.collect(client, output, "math", read["id"], grade["id"])
        assert evidence["retained_grade"] == "20.00"
        assert evidence["decisions_match"] and all(evidence["proposals_match"].values())
        assert evidence["receipts"]["read"]["receipts"][0]["request_id"] == "req_fixture_read"
        assert (output / "preuve-math" / "copie.pdf").read_bytes().startswith(b"%PDF")
        assert "test-key" not in (output / "preuve-math" / "reception.json").read_text()
