from decimal import Decimal
import json

import pytest
from fastapi import HTTPException

from atelier.assistance import apply_analysis, plan, still_current
from atelier.grading import Criterion, check_proposal, score
from atelier.provider_storage import ProviderError
from atelier.providers import _inference_body, _parse_inference
from atelier.store import dump

from test_providers import providers, response


@pytest.fixture
def body():
    rubric = [Criterion(id=key, question=question, label=f"Calcul {key}", max=maximum,
                        values=values).model_dump()
              for key, question, maximum, values in (
                  ("3.3.1", "3.3", "0.75", ["0", "0.25", "0.75"]),
                  ("3.1.6", "3.1", "1.25", ["0", "1.25"]),
                  ("3.2.1", "3.2", "2", ["0", "2"]))]
    pages = [{"id": 41, "position": 0, "number": 6, "file_id": 6, "role": "answer", "digest": "first"},
             {"id": 25, "position": 1, "number": 2, "file_id": 6, "role": "continuation", "digest": "second"}]
    regions = [{"id": "R1", "question": "3.1", "page_id": 41, "box": [.1, .1, .4, .2],
                "text": "Voir la preuve P2", "validated": True, "kind": "text", "arrow_to": "R2"},
               {"id": "R2", "question": "3.3", "page_id": 25, "box": [.1, .1, .4, .2],
                "text": "Croissante et majorée", "validated": True, "kind": "text"},
               {"id": "R3", "question": "3.2", "page_id": 25, "box": [.1, .4, .4, .2],
                "text": "Hypothèse abandonnée", "validated": True, "crossed_out": True, "kind": "text"}]
    return {"pages": pages, "student": None,
            "copy": {"id": 8, "version": 2, "page_ids": [41, 25], "complete": True, "regions": regions,
                     "attendance": "present", "student_id": 1, "decisions": {}, "proposals": {},
                     "masks": [{"page_id": page["id"], "approved": True, "boxes": []} for page in pages]},
            "assessment": {"version": 3, "rubric": rubric, "profile": "Maths", "rounding": "0.25", "subject": "Sujet global",
                           "reference": "Corrigé global", "structured_rubric": {
                               "digest": "a" * 64, "format_version": "1", "declared_version": "2.0", "unit": "0.25",
                               "question_exercises": {"3.3": "3", "3.1": "3", "3.2": "3"},
                               "allow_cross_question_evidence": True, "blocked_questions": [],
                               "rules": ["Accepter les renvois vers une preuve ailleurs."], "data": {"n": "n ≥ 1"}},
                           "question_references": {item["question"]: {"exercise": "3", "statement": "Justifier.",
                               "reference": "Corrigé", "dependencies": [], "figure_ids": []} for item in rubric}}}


def proposal(key="3.3.1", points="0.25", status="partiel", region="R2", page=2, quote="Croissante et majorée", error=None):
    return {"criterion_id": key, "points": points, "status": status, "region_id": region, "page_pdf": page,
            "quote": quote, "erreur_source": error, "contradiction": False,
            "observation": "L’argument ne va pas jusqu’à la convergence."}


def test_course_field_labels_are_content_not_private_schema_keys(body):
    from atelier.provider_payload import validate_payload

    body["assessment"]["structured_rubric"]["data"] = {"name": "Nom du champ HTML.", "history": "Historique fictif d’un navigateur."}
    prepared = plan(None, None, body["copy"]["id"], source={"kind": "grade", "question": "3.1"}, body=body)
    validate_payload("grade", prepared["payload"])
    assert prepared["payload"]["structured_reference"]["data"] == [
        {"label": "name", "text": "Nom du champ HTML."}, {"label": "history", "text": "Historique fictif d’un navigateur."}]


def test_plan_scopes_rules_and_pages_and_leaves_ocr_independent(body):
    copy, assessment = body["copy"], body["assessment"]
    assessment["structured_rubric"]["blocked_questions"] = ["3.2"]
    prepared = plan(None, None, copy["id"], source={"kind": "grade", "question": "3.1"}, body=body)
    assert prepared["criterion_ids"] == ["3.1.6"]
    assert prepared["payload"]["structured_reference"]["rules"] == assessment["structured_rubric"]["rules"]
    assert prepared["payload"]["structured_reference"]["data"] == [{"label": "n", "text": "n ≥ 1"}]
    assert [(item["id"], item["page_pdf"]) for item in prepared["payload"]["regions"]] == [("R1", 1), ("R2", 2)]
    assert prepared["proof_pages"]["R2"] == {"page_id": 25, "page_pdf": 2, "source_file_id": 6, "source_page": 2, "digest": "second"}
    assert "proof_pages" not in prepared["payload"]
    with pytest.raises(HTTPException, match="références"):
        plan(None, None, copy["id"], source={"kind": "grade", "question": "3.2"}, body=body)
    before = plan(None, None, copy["id"], source={"kind": "read"}, body=body)["payload"]
    assessment["structured_rubric"]["rules"].append("Vérifier la croissance avant la convergence.")
    assert not still_current(None, None, copy["id"], prepared, body=body)
    assert plan(None, None, copy["id"], source={"kind": "read"}, body=body)["payload"] == before


@pytest.mark.parametrize("extra", [
    {"status": "valide"}, {"points": "0.50"}, {"points": None}, {"region_id": "R3"}, {"page_pdf": 6},
    {"erreur_source": "inconnu"}, {"erreur_source": "3.3.1"},
])
def test_malformed_proof_or_status_fails_before_proposal(body, extra):
    with pytest.raises(HTTPException):
        check_proposal(body["assessment"], body["copy"], {**proposal(), **extra})


def test_only_explicit_links_support_cross_question_proofs_and_absence(body):
    assessment, copy = body["assessment"], body["copy"]
    shared = proposal("3.1.6", "1.25", "valide")
    assert check_proposal(assessment, copy, shared)["points"] == "1.25"
    copy["regions"][0]["arrow_to"] = None
    with pytest.raises(HTTPException):
        check_proposal(assessment, copy, shared)
    omitted = proposal("3.2.1", "0", "non_traite", None, None, None)
    assert check_proposal(assessment, copy, omitted)["points"] == "0"
    copy["regions"][2]["validated"] = False
    with pytest.raises(HTTPException):
        check_proposal(assessment, copy, omitted)
    copy["regions"] = [copy["regions"][0]]
    with pytest.raises(HTTPException):
        check_proposal(assessment, copy, omitted)


def test_structured_contract_is_separate_and_rejects_model_totals(body):
    context = plan(None, None, 8, source={"kind": "grade"}, body=body)["payload"]
    request = _inference_body("openai", "modele-fictif", "grade", context, [])
    schema = request["text"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert "page_pdf" in schema["$defs"]["StructuredProposal"]["required"]
    assert "erreur_source" in schema["$defs"]["StructuredProposal"]["required"]
    payload = {"copy_id": "8", "status": "a_verifier", "proposals": [
        proposal(points=None, status="a_verifier", region=None, page=None, quote=None)]}
    assert _parse_inference(response(payload), "grade", structured=True)["result"] == payload
    with pytest.raises(ProviderError, match="schéma"):
        _parse_inference(response({**payload, "note_sur_20": 25}), "grade", structured=True)
    with pytest.raises(ProviderError, match="schéma"):
        _parse_inference(response({**payload, "status": "corrigee"}), "grade", structured=True)
    legacy = _inference_body("openai", "modele-fictif", "grade", {"profile": "Maths"}, [])
    assert legacy["text"]["format"]["name"] != request["text"]["format"]["name"]


def test_bounds_keep_indecidable_proposals_distinct_from_human_decisions(body):
    assessment, copy = body["assessment"], body["copy"]
    copy["proposals"] = {"3.3.1": proposal(), "3.2.1": proposal("3.2.1", "0", "non_traite", None, None, None)}
    scores = score(assessment, copy)
    assert scores["grade"] is None and scores["total"] == "0"
    computed = scores["proposal_score"]
    assert Decimal(computed["total"]) == Decimal("0.25")
    assert computed["grade"] is None
    assert computed["bounds_on_20"] == ["1.25", "7.50"]
    assert computed["exercises"]["3"]["total"] is None
    copy["proposals"]["3.1.6"] = proposal("3.1.6", "1.25", "valide")
    scores = score(assessment, copy)
    assert scores["proposal_score"]["grade"] == "7.50"
    assert scores["grade"] is None and scores["total"] == "0"
    assert scores["proposal_score"]["exercises"]["3"]["total"] == "1.50"


def test_supplemental_api_trial_has_independent_contract_and_two_sealed_operations(tmp_path, monkeypatch, providers):
    import httpx

    from atelier.jobs import claim
    from atelier.store import Store
    from atelier.worker import process
    from test_providers import transport
    from test_receipts import browser

    store = Store(tmp_path)
    store.init()
    providers.configure_provider(store.config, {"api_key": "structured-fictive", "project": "proj_fictif"})
    model = "fictionnel-01"
    requests = []

    def simulated(request):
        envelope = json.loads(request.content)
        context = json.loads(envelope["input"][0]["content"][0]["text"])
        schema = envelope["text"]["format"]["name"]
        requests.append(schema)
        assert schema.endswith("_json") and envelope["text"]["format"]["strict"] is True
        assert len(envelope["input"][0]["content"]) == 1
        outcomes = [
            proposal("V1", "1", "valide", "R1", 1, "x² = 9"),
            proposal("V2", "0.5", "partiel", "R1", 1, "x = 3"),
        ]
        return httpx.Response(200, json=response({"copy_id": context["copy_id"], "status": "corrigee", "proposals": outcomes}))

    transport(monkeypatch, providers, simulated)
    with browser(store) as client:
        client.get("/api/v1/health")
        endpoint = "/api/v1/providers/openai/qualification"
        inputs = {"campaign": "structured", "ceiling": "5", "allowance": "1", "model": model}
        quoted = client.post(endpoint + "/preview", json=inputs)
        assert quoted.status_code == 200, quoted.text
        quoted = quoted.json()
        assert quoted["max_sends"] == 2
        assert [Decimal(step["reserve"]) for step in quoted["operations"]] == [Decimal(".5"), Decimal(".5")]
        assert requests == []
        launch = client.post(endpoint, json={**inputs, **{key: quoted[key] for key in ("nonce", "token")}})
        assert launch.status_code == 202, launch.text
        for _ in range(2):
            with store.transaction(write=True) as conn:
                job = claim(conn)
            process(store, job)
        latest = client.get(endpoint + "?campaign=structured").json()
        assert [row["state"] for row in latest["jobs"]] == ["succeeded", "succeeded"]
        assert [row["attempts_sent"] for row in latest["jobs"]] == [1, 1]
        assert len(requests) == 2
        assert sorted(providers.provider_status(store.config)["openai"]["qualified"][model]) == ["grade_structured", "verify_structured"]
        retried = client.post(endpoint + "/preview", json=inputs).json()
        assert retried["max_sends"] == 0 and len(retried["reused"]) == 2 and retried["reserve"] == "0"
        # Les preuves SQL reviennent avec l’archive, contrairement à la configuration privée.
        (store.config / providers.QUALIFICATIONS).unlink()
        assert not providers.provider_status(store.config)["openai"]["qualified"]
        recovered = client.post(endpoint + "/preview", json=inputs).json()
        assert recovered["max_sends"] == 0 and recovered["reserve"] == "0" and len(requests) == 2
        assert sorted(providers.provider_status(store.config)["openai"]["qualified"][model]) == ["grade_structured", "verify_structured"]
        assert not client.get(endpoint).json()["jobs"]


def test_daily_structured_response_uses_preflight_version_and_preserves_human_points(tmp_path, monkeypatch, providers):
    import httpx

    from atelier import operations
    from atelier.copies import CopyPatch, current, patch_copy, record_decision
    from atelier.grading import DecisionInput
    from atelier.jobs import claim, set_budget
    from atelier.store import one, load
    from atelier.worker import process
    from test_assisted_workflow import assigned_copy
    from test_providers import transport
    from test_receipts import browser

    store, copy_id, first_page = assigned_copy(tmp_path)
    model = "fictionnel-01"
    providers.configure_provider(store.config, {"api_key": "structured-fictive", "project": "proj_fictif"})
    qualified = {"grade": True}
    monkeypatch.setattr(operations, "provider_status", lambda _: {"openai": {"qualified": {model: qualified}}})
    with store.transaction(write=True) as conn:
        body = current(conn, copy_id)
        assessment = body["assessment"]
        second_page = one(conn, "SELECT id FROM source_page WHERE number=2")["id"]
        revision = {"structured_rubric": {"format_version": "1", "rules": ["La méthode par racine est admise."],
                    "data": {"equation": "x² = 4"}, "unit": "0.25", "blocked_questions": [],
                    "question_exercises": {"Q1": "1"}},
                    "question_references": {"Q1": {"exercise": "1", "statement": "Résoudre x² = 4.",
                    "reference": "Les racines valent ±2.", "dependencies": [], "figure_ids": []}},
                    "reference_sources": []}
        conn.execute("UPDATE assessment_revision SET data=? WHERE assessment_id=? AND version=?",
                     (dump({**assessment, **revision}), assessment["id"], assessment["version"]))
        copy = patch_copy(conn, copy_id, CopyPatch(version=body["copy"]["version"], complete=True,
                          page_ids=[second_page, first_page], regions=[{"id": "R1", "page_id": first_page,
                          "question": "Q1", "text": "x = ±2", "kind": "formula", "validated": True,
                          "box": [.1, .1, .4, .1]}]))["copy"]
        copy = record_decision(conn, copy_id, DecisionInput(version=copy["version"], criterion_id="C1",
                               points="1.5", region_id="R1", motive="La manipulation manque de justification."))["copy"]
        set_budget(conn, "1")
    invocations = []

    def mocked(request):
        sent = json.loads(request.content)
        context = json.loads(sent["input"][0]["content"][0]["text"])
        assert context["structured_reference"]["rules"] == revision["structured_rubric"]["rules"]
        assert "reference_sources" not in context and "score" not in context
        assert context["regions"][0]["page_pdf"] == 2
        assert "[masqué]" not in context["regions"][0]["text"]
        invocations.append(sent["text"]["format"]["name"])
        outcome = {"copy_id": context["copy_id"], "status": "corrigee", "proposals": [
            proposal("C1", "2", "valide", "R1", 2, "x = ±2"),
        ]}
        return httpx.Response(200, json=response(outcome, id="resp_structured_fictive"),
                              headers={"x-request-id": "req_structured_fictive"})

    transport(monkeypatch, providers, mocked)
    request = {"kind": "grade", "provider": "openai", "model": model, "estimate": "0.1", "version": copy["version"], "question": "Q1"}
    endpoint = f"/api/v1/copies/{copy_id}/jobs"
    with browser(store) as client:
        quoted = client.post(endpoint + "/preview", json=request).json()
        assert "barème JSON" in quoted["send_blocker"]
        assert not invocations
        denied = client.post(endpoint, json={**request, "preview_token": quoted["preview_token"],
                                             "account_stamp": quoted["account"]["stamp"]})
        assert denied.status_code == 409
        qualified["grade_structured"] = True
        quoted = client.post(endpoint + "/preview", json=request).json()
        accepted = client.post(endpoint, json={**request, "preview_token": quoted["preview_token"],
                                               "account_stamp": quoted["account"]["stamp"]})
        assert accepted.status_code == 202, accepted.text
        with store.transaction(write=True) as conn:
            queued = claim(conn)
        process(store, queued)
        assert invocations == ["atelier_grade_v1_0_json"]
        latest = client.get(f"/api/v1/jobs/{queued['id']}").json()
        assert latest["state"] == "awaiting_review", latest
        receipt, = client.get(f"/api/v1/jobs/{queued['id']}/receipts").json()["receipts"]
        assert receipt["response_id"] == "resp_structured_fictive"
    with store.transaction() as conn:
        reviewed = current(conn, copy_id)["copy"]
        assert reviewed["decisions"]["C1"]["points"] == "1.5"
        assert reviewed["proposals"]["C1"]["points"] == "2"
        assert reviewed["proposals"]["C1"]["proof_page"]["source_page"] == 1
        assert reviewed["proposals"]["C1"]["proof_page"]["page_pdf"] == 2
        assert reviewed["proposals"]["C1"]["reading_revision"] == copy["version"]
        assert Decimal(reviewed["score"]["grade"]) == 15
        assert Decimal(reviewed["score"]["proposal_score"]["grade"]) == 20
