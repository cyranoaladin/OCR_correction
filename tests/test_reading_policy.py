from atelier.assessment_routes import update_rubric
from atelier.copies import current
from atelier.grading import RubricInput
from test_receipts import browser
from test_verification_risks import prepared_copy


ROOT = "/api/v1/reading-qualifications"


def setup(tmp_path, monkeypatch):
    store, copy_id, copy = prepared_copy(tmp_path)
    monkeypatch.setattr("atelier.providers.provider_identity", lambda *_: "compte-isole-fictif")
    return store, copy_id, copy["assessment_id"]


def evidence(assessment, kind="synthetic"):
    return {"assessment_id": assessment, "content": "text", "provider": "openai",
            "model": "fictif-verification", "reported_model": "fictif-2026-01",
            "evidence_kind": kind, "reference": "Dossier fictif de contrôle", "held_out_count": 20,
            "results": "20 cas fictifs, 3 écarts annotés, aucune identité réelle.",
            "teacher_attested": True}


def activate(client, record_id, assessment, key="activate-reading-policy-fiction"):
    return client.post(f"{ROOT}/{record_id}/policies", json={
        "assessment_id": assessment, "sample_percent": 20, "confirmed": True,
    }, headers={"Idempotency-Key": key})


def test_full_review_default_and_synthetic_certificate_cannot_activate(tmp_path, monkeypatch):
    store, copy, assessment = setup(tmp_path, monkeypatch)
    with browser(store) as client:
        assert client.get(f"{ROOT}?assessment_id={assessment}").status_code == 403
        client.get("/")
        view = client.get(f"{ROOT}?assessment_id={assessment}")
        assert view.status_code == 200, view.text
        assert view.json()["full_review_default"]
        assert view.json()["records"] == []
        proof = client.post(ROOT, json=evidence(assessment), headers={"Idempotency-Key": "qualif-synthetique-fictive"})
        assert proof.status_code == 201, proof.text
        assert proof.json()["state"] == "synthetic"
        assert proof.json()["results"] == evidence(assessment)["results"]
        assert activate(client, proof.json()["id"], assessment).status_code == 409
        assert client.get(f"{ROOT}?assessment_id={assessment}").json()["policies"] == []


def test_changed_prompt_or_rubric_expires_a_previous_scoped_policy_without_losing_history(tmp_path, monkeypatch):
    store, copy, assessment = setup(tmp_path, monkeypatch)
    records = evidence(assessment, "representative")
    with browser(store) as client:
        client.get("/")
        assert client.post(ROOT, json={**records, "teacher_attested": False}).status_code == 422
        entered = client.post(ROOT, json=records)
        assert entered.status_code == 201, entered.text
        saved = entered.json()
        enrolled = activate(client, saved["id"], assessment)
        assert enrolled.status_code == 201, enrolled.text
        assert enrolled.json()["sample_percent"] == 20
        assert activate(client, saved["id"], assessment).json()["id"] == enrolled.json()["id"]
        assert client.get(f"{ROOT}?assessment_id={assessment}").json()["policies"][0]["state"] == "active"
        from atelier import provider_payload
        read = provider_payload.prompt_and_format
        monkeypatch.setattr(provider_payload, "prompt_and_format", lambda kind: (read(kind)[0] + " Consigne modifiée.", read(kind)[1]))
        disabled = client.get(f"{ROOT}?assessment_id={assessment}").json()
        assert disabled["records"][0]["state"] == "stale"
        assert disabled["policies"][0]["state"] == "stale"
        assert disabled["records"][0]["fingerprints"] == saved["fingerprints"]
        assert disabled["records"][0]["results"] == saved["results"]
        assert activate(client, saved["id"], assessment, key="activate-after-change-fiction").status_code == 409
        monkeypatch.setattr(provider_payload, "prompt_and_format", read)
        assert client.get(f"{ROOT}?assessment_id={assessment}").json()["policies"][0]["state"] == "stale"
        monkeypatch.setattr(provider_payload, "prompt_and_format", lambda kind: (read(kind)[0] + " Consigne modifiée.", read(kind)[1]))
        successor = client.post(ROOT, json={**records, "reference": "Nouvelle qualification fictive"}).json()
        assert activate(client, successor["id"], assessment, key="activate-successor-fiction").status_code == 201
        monkeypatch.setattr(provider_payload, "prompt_and_format", read)
        restored = client.get(f"{ROOT}?assessment_id={assessment}").json()
        assert [item["state"] for item in restored["policies"]] == ["stale", "stale"]
        monkeypatch.setenv("ATELIER_PDF_DPI", "200")
        assert "preprocessing" in client.get(f"{ROOT}?assessment_id={assessment}").json()["records"][1]["changed"]
        with store.transaction(write=True) as conn:
            original = current(conn, copy)["assessment"]
            update_rubric(conn, assessment, RubricInput(version=original["version"], subject=original["subject"],
                reference=original["reference"], rubric=[{**item, "rules": "Barème modifié."} for item in original["rubric"]]))
        compared = client.get(f"{ROOT}?assessment_id={assessment}").json()
        assert compared["records"][0]["state"] == "stale"
        assert "rubric" in compared["records"][0]["changed"]


def test_rollback_without_consultation_cannot_reactivate_older_opt_in(tmp_path, monkeypatch):
    from atelier.provider_storage import save_record

    store, copy, assessment_id = setup(tmp_path, monkeypatch)
    with browser(store) as client:
        client.get("/")
        entered = client.post(ROOT, json=evidence(assessment_id, "representative")).json()
        activation = activate(client, entered["id"], assessment_id).json()
        with store.transaction(write=True) as conn:
            assessment = current(conn, copy)["assessment"]
            draft = {key: assessment[key] for key in ("subject", "reference", "rubric", "rounding")}
            changed = update_rubric(conn, assessment_id,
                                   RubricInput(**{**draft, "version": assessment["version"], "subject": "Énoncé temporaire."}))
            update_rubric(conn, assessment_id, RubricInput(**draft, version=changed["version"]))
        save_record(store.config, "openai.json", {"revision": "b" * 32})
        restored = client.get(f"{ROOT}?assessment_id={assessment_id}").json()
        assert restored["records"][0]["state"] == "qualified"
        history = restored["policies"][0]
        assert history["state"] == "stale"
        assert history["id"] == activation["id"]
        assert set(history["changes"]) == {"assessment_version", "connection_revision"}
        assert activate(client, entered["id"], assessment_id, key="reconfirm-same-inputs-fiction").status_code == 201
        statuses = client.get(f"{ROOT}?assessment_id={assessment_id}").json()["policies"]
        assert [entry["state"] for entry in statuses] == ["active", "stale"]


def injected_reading(store, copy_id, identity, reported_model="fictif-2026-01"):
    from atelier.assistance import apply_analysis, plan
    from atelier.copies import CopyPatch, patch_copy
    from atelier.jobs import enqueue, set_budget, transition
    from atelier.store import one

    with store.transaction(write=True) as conn:
        body = current(conn, copy_id)
        page_id = body["pages"][0]["id"]
        copy = patch_copy(conn, copy_id, CopyPatch(version=body["copy"]["version"],
            masks=[{"page_id": page_id, "approved": True, "boxes": []}]))["copy"]
        set_budget(conn, "1")  # Isolated fixture only. No provider request.
        prepared = plan(store, conn, copy_id, source={"kind": "read", "provider": "openai", "model": "fictif-verification"})
        queued = enqueue(conn, "read", copy_id, {"identity": identity, "plan": prepared},
                         "openai", "fictif-verification", "0.02")
        job = one(conn, "SELECT * FROM job WHERE id=?", (queued["id"],))
        regions = [{"page_id": str(page_id), "kind": "text", "box": [.1, y, .4, .06],
                    "text": f"Ligne fictive {position}.", "question": "Q1", "presentation": None,
                    "issue": "Un passage manque." if position == 3 else None,
                    "impact": 2 if position == 3 else 0, "alternatives": []}
                   for position, y in enumerate((.60, .69, .78, .87))]
        assert apply_analysis(conn, job, {"regions": regions})["regions"] == 4
        transition(conn, job["id"], "awaiting_review", result={"model": reported_model, "application": {"applied": True}})
        return current(conn, copy_id)["copy"]


def test_sampled_reading_needs_explicit_individual_sample_and_preserves_doubt(tmp_path, monkeypatch):
    from atelier.copies import get_copy, persist

    store, copy_id, assessment = setup(tmp_path, monkeypatch)
    copy = injected_reading(store, copy_id, "compte-isole-fictif")
    with browser(store) as client:
        client.get("/")
        certified = client.post(ROOT, json=evidence(assessment, "representative")).json()
        active = activate(client, certified["id"], assessment).json()
        route = f"{ROOT}/copies/{copy_id}"
        payload = {"version": copy["version"], "policy_id": active["id"]}
        preview = client.post(route + "/preview", json=payload).json()
        assert len(preview["sample"]) == 1
        assert len(preview["eligible"]) == 3 and not preview["ready"]
        assert client.post(route + "/confirm", json={**payload, "token": preview["token"], "confirmed": True}).status_code == 409
        sample = preview["sample"][0]
        with store.transaction(write=True) as conn:
            refined = [{**region, "validated": True} if region["id"] == sample else region for region in copy["regions"]]
            draft = get_copy(conn, copy_id)
            draft["regions"] = refined
            persist(conn, draft, "revue individuelle fictive")
            version = draft["version"]
        payload["version"] = version
        verified = client.post(route + "/preview", json=payload).json()
        assert verified["sample"] == [sample]
        assert verified["ready"]
        assert client.post(route + "/confirm", json={**payload, "token": preview["token"], "confirmed": True}).status_code == 409
        confirmed = client.post(route + "/confirm", json={**payload, "token": verified["token"], "confirmed": True})
        assert confirmed.status_code == 200, confirmed.text
        read = confirmed.json()["copy"]
        assert set(read["reading_acceptances"]) == set(verified["eligible"]) - {sample}
        assert any(item.get("issue") == "Un passage manque." and not item["validated"] for item in read["regions"])
        assert next(item for item in read["regions"] if item["id"] == sample)["validated"]
        individual = next(iter(read["reading_acceptances"]))
        independent = client.post(f"{route}/regions/{individual}/confirm-individually",
                                  json={"version": read["version"], "confirmed": True})
        assert independent.status_code == 200, independent.text
        assert individual not in independent.json()["copy"]["reading_acceptances"]
        historic = client.get(f"/api/v1/copies/{copy_id}/history/{read['version']}").json()["data"]
        assert historic["reading_acceptances"][individual]["policy_id"] == active["id"]
