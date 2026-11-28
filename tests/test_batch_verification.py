from concurrent.futures import ThreadPoolExecutor

from atelier.copies import CopyInput, CopyPatch, create_copy, patch_copy
from atelier.jobs import budget, claim, recover, set_budget
from atelier.store import one
from test_receipts import browser
from test_providers import providers
from test_verification_risks import prepared_copy


def test_grouped_verification_is_bounded_versioned_and_idempotent(tmp_path, monkeypatch, providers):
    store, eligible, copy = prepared_copy(tmp_path)
    with store.transaction(write=True) as conn:
        blocked = create_copy(conn, copy["assessment_id"], CopyInput())
        set_budget(conn, "1")
    providers.configure_provider(store.config, {"api_key": "fictive-groupe"})
    monkeypatch.setattr("atelier.operations.provider_status", lambda *_: {
        "openai": {"qualified": {"fictive": {"verify": True}}},
    })
    endpoint = f"/api/v1/assessments/{copy['assessment_id']}/jobs"
    proposal = {"kind": "verify", "verification_reason": "scoring_disagreement", "provider": "openai",
                "estimate": "0.02", "model": "fictive", "question": "Q1", "criterion_id": "C1",
                "entries": [{"copy_id": eligible, "version": copy["version"]},
                            {"copy_id": blocked["id"], "version": blocked["version"]}]}

    with browser(store) as client:
        initial = client.post(endpoint + "/preview", json=proposal)
        assert initial.status_code == 200, initial.text
        preview = initial.json()
        assert preview["maximum_sends"] == 1
        assert preview["tasks"] == 1
        assert preview["planned"][0]["copy_id"] == eligible
        assert preview["planned"][0]["verification"]["reason"] == "scoring_disagreement"
        assert preview["excluded"][0]["copy_id"] == blocked["id"]
        with store.transaction() as conn:
            assert budget(conn)["reserved"] == "0"
            assert conn.execute("SELECT count(*) FROM job").fetchone()[0] == 0
        assert client.post(endpoint, json=proposal).status_code == 409
        sending = {**proposal, "account_stamp": preview["account"]["stamp"], "preview_token": preview["preview_token"], "preview_nonce": preview["preview_nonce"]}
        assert client.post(endpoint, json={**sending, "verification_reason": "unknown_method"}).status_code == 409
        with ThreadPoolExecutor(3) as threads:
            results = list(threads.map(lambda key: client.post(endpoint, json=sending, headers={
                "Idempotency-Key": f"autre-cle-{key}"}), range(3)))
        assert all(result.status_code == 202 for result in results), [result.text for result in results]
        assert len({result.json()["jobs"][0]["id"] for result in results}) == 1
    with store.transaction(write=True) as conn:
        job = claim(conn)
        conn.execute("UPDATE job SET sent=1 WHERE id=?", (job["id"],))
        recover(conn, all_running=True)
        updated = patch_copy(conn, eligible, CopyPatch(version=copy["version"], feedback="Retouche humaine."))
        assert updated["copy"]["decisions"]["C1"]["status"] == "evalue"
    with browser(store) as restarted:
        replay = restarted.post(endpoint, json=sending)
        assert replay.status_code == 202
        assert replay.json()["jobs"][0]["state"] == "outcome_unknown"
        assert restarted.post(endpoint, json={**sending, "preview_token": "0" * 64}).status_code == 409
    with store.transaction() as conn:
        assert one(conn, "SELECT count(*) AS n FROM job")["n"] == 1
        assert budget(conn)["unknown"] == "0.02"
