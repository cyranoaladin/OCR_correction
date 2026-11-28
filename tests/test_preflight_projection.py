from atelier.copies import CopyInput, CopyPatch, create_copy, patch_copy, record_decision
from atelier.grading import DecisionInput
from atelier.jobs import claim, set_budget
from atelier.worker import process
from test_feedback_single_send import confirm, draft, preflight
from test_providers import providers
from test_receipts import browser


def test_reused_draft_has_zero_additional_reserve_even_with_another_requested_amount(draft):
    store, routes, calls = draft
    path, args = routes["copie"]
    with browser(store) as client:
        previous = confirm(client, preflight(client, routes["copie"]))
        with store.transaction(write=True) as conn:
            row = claim(conn)
        for state in ("running", "awaiting_review"):
            if state == "awaiting_review":
                process(store, row)
            result = client.post(path + "/preview", json={**args, "estimate": "0.09"})
            assert result.status_code == 200
            quote = result.json()
            assert quote["estimate"] == quote["cost_estimate"] == "0"
            detail, = quote["planned"]
            assert detail["reused_job_id"] == previous["id"] and detail["reserve"] == "0"
            assert "pricing" not in detail
            assert quote["maximum_sends"] == 0
        assert len(calls) == 1


def test_mixed_batch_projects_only_new_reservations(draft):
    store, routes, _ = draft
    path, args = routes["lot"]
    with browser(store) as client:
        existing = confirm(client, preflight(client, routes["copie"]))
        with store.transaction(write=True) as conn:
            set_budget(conn, "1")
            ass, student = conn.execute("SELECT assessment_id, student_id FROM submission LIMIT 1").fetchone()
            page = conn.execute("SELECT id FROM source_page WHERE number=2").fetchone()[0]
            new = create_copy(conn, ass, CopyInput(student_id=student, attempt=2, complete=True, page_ids=[page]))
            new = patch_copy(conn, new["id"], CopyPatch(version=new["version"], regions=[{
                "id":"R2", "page_id":page, "box":[.1,.1,.4,.1], "question":"Q1", "text":"x = 2", "validated":True,
            }]))["copy"]
            new = record_decision(conn, new["id"], DecisionInput(version=new["version"], criterion_id="C1",
                                  region_id="R2", points="1", motive="Une solution est justifiée."))["copy"]
        entries = [*args["entries"], {"copy_id":new["id"], "version":new["version"]}]
        result = client.post(path + "/preview", json={**args, "entries":entries, "estimate":"0.09"})
        assert result.status_code == 200, result.text
        quote = result.json()
        first, second = quote["planned"]
        assert quote["maximum_sends"] == 1 and quote["estimate"] == "0.09"
        assert first["reserve"] == "0" and first["reused_job_id"] == existing["id"] and "pricing" not in first
        assert second["reserve"] == "0.09" and "reused_job_id" not in second and "pricing" in second
