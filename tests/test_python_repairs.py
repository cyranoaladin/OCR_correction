import hashlib

import pytest

from test_audit_pedagogie import copy_from_image, patch_copy, post_json, printed, process_queued
from test_receipts import browser


READING = "def premier(elements):\n    return elements[0]"
REPAIR = "def premier(elements):\n    return elements[0] if elements else None"
CASES = [
    {"function": "premier", "args": [[12, 10]], "expected": 12},
    {"function": "premier", "args": [[]], "expected": None},
]


def code_copy(tmp_path):
    raw = printed(READING, font_size=40)
    store, copy, page = copy_from_image(tmp_path, raw)
    region = {"id": "PY", "page_id": page, "kind": "code", "question": "Q1",
              "box": [.04, .14, .85, .22], "text": READING, "validated": True}
    return store, copy, page, raw, region


def code_sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_initial_and_repaired_checks_keep_distinct_programs_results_and_provenance(tmp_path):
    store, copy_id, page, original, region = code_copy(tmp_path)
    path = f"/api/v1/copies/{copy_id}"
    endpoint = path + "/checks/python"
    with browser(store) as client:
        saved = patch_copy(client, path, {"version": 1, "regions": [region]})
        before = client.get(f"/api/v1/pages/{page}/image").content
        payload = {"version": saved["version"], "region_id": region["id"], "cases": CASES}
        base_job = post_json(client, endpoint, payload, status=202)
        repair_job = post_json(client, endpoint, {**payload, "repair": REPAIR}, status=202)
        assert base_job["id"] != repair_job["id"]
        base = process_queued(store, client, base_job["id"])
        repaired = process_queued(store, client, repair_job["id"])
        assert base["result"]["code_role"] == "reading" and repaired["result"]["code_role"] == "repair"
        assert base["result"]["code_sha256"] == repaired["result"]["reading_sha256"] == code_sha(READING)
        assert repaired["result"]["code_sha256"] == code_sha(REPAIR)
        assert [item["passed"] for item in base["result"]["cases"]] == [True, False]
        assert [item["passed"] for item in repaired["result"]["cases"]] == [True, True]
        after = client.get(path).json()["copy"]
        assert after == saved and after["decisions"] == {} and after["score"]["grade"] is None
        assert client.get(f"/api/v1/pages/{page}/image").content == before
    with browser(store) as reopened:
        history = reopened.get(endpoint + "/history", params={"region_id": region["id"]}).json()
        assert [(item["job_id"], item["code_role"]) for item in history] == [
            (repair_job["id"], "repair"), (base_job["id"], "reading")]
        record = reopened.get(f"{endpoint}/history/{repair_job['id']}").json()
        assert record["reading"] == READING and record["repair"] == REPAIR
        assert record["source"] == {"page_id": page, "original_sha256": hashlib.sha256(original).hexdigest()}
        assert "-    return elements[0]" in record["diff"]
        assert "+    return elements[0] if elements else None" in record["diff"]
        assert record["reading_sha256"] != record["repair_sha256"]
        assert reopened.get(f"/api/v1/copies/{copy_id + 99}/checks/python/history/{repair_job['id']}").status_code == 404


def test_pending_repair_never_runs_if_authoritative_reading_is_reopened(tmp_path, monkeypatch):
    store, copy_id, _, _, region = code_copy(tmp_path)
    path = f"/api/v1/copies/{copy_id}"
    endpoint = path + "/checks/python"
    with browser(store) as client:
        saved = patch_copy(client, path, {"version": 1, "regions": [region]})
        payload = {"version": saved["version"], "region_id": region["id"], "cases": CASES, "repair": REPAIR}
        pending = post_json(client, endpoint, payload, status=202)
        reopened = patch_copy(client, path, {"version": saved["version"], "regions": [
            {**region, "validated": False, "issue": "Indentation à revoir.", "impact": 3},
        ]})
        monkeypatch.setattr("atelier.worker.run_python", lambda *_: pytest.fail("Une lecture indéterminée ne peut être exécutée."))
        result = process_queued(store, client, pending["id"])
        assert result["state"] == "failed" and result["result"] is None
        assert client.post(endpoint, json={**payload, "version": reopened["version"]}).status_code == 409
        historical = client.get(f"{endpoint}/history/{pending['id']}").json()
        assert historical["reading"] == READING and historical["repair"] == REPAIR
        assert client.get(path).json()["copy"]["score"]["grade"] is None
