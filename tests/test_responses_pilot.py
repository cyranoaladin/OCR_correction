"""Acceptance at the simulated Responses HTTP boundary on wholly synthetic work."""

import base64
from copy import deepcopy
import json
import re

import httpx
import pytest

from atelier.assistance import check_structured_output, plan
from atelier.grading import check_proposal, score
from atelier.circuit_verification import CIRCUIT_VERIFY, witness
from test_providers import jpeg, providers, response, transport
from test_structured_rubric_correction import body, proposal


@pytest.fixture
def pilot():
    from scripts.responses_pilot import simulate

    return simulate


def fixture_plan(body):
    body = deepcopy(body)
    ref = body["assessment"]["question_references"]["3.3"]
    ref.update(variants="Admettre une preuve graphique ou algébrique.", dependencies=["3.1"])
    body["copy"]["regions"][1]["kind"] = "figure"
    return plan(None, None, body["copy"]["id"],
                source={"kind": "grade", "question": "3.3", "provider": "openai"}, body=body)


def capture(pilot, payload, *, kind="grade", images=None, model="gpt-6.2-sol", variant="Variante secrète A",
            project="proj_synth_a"):
    requests = []
    def receive(request):
        requests.append(request)
        return httpx.Response(200, json=response({"copy_id": "8", "status": "corrigee",
                                                  "proposals": [proposal()]}))
    pilot(model=model, kind=kind, payload=payload, images=[jpeg()] if images is None else images,
          variant=variant, project=project, transport=httpx.MockTransport(receive))
    (request,) = requests
    assert request.method == "POST" and request.url.path.endswith("/responses")
    assert request.url.host.endswith(".invalid") and "Authorization" not in request.headers
    assert request.headers["OpenAI-Project"] == project
    return json.loads(request.content)


def user_content(wire):
    user, = [message for message in wire["input"] if message["role"] == "user"]
    return user["content"]


def logical_parts(wire):
    shared, variable = [json.loads(item["text"]) for item in user_content(wire) if item["type"] == "input_text"]
    return shared, variable


def test_http_contract_for_grade_preserves_roles_proof_and_schema(pilot, body, providers, monkeypatch, tmp_path):
    prepared = fixture_plan(body)
    payload = prepared["payload"]
    wire = capture(pilot, payload)
    real_requests = []
    def receive(request):
        real_requests.append(json.loads(request.content))
        return httpx.Response(200, json=response({"copy_id": "8", "status": "corrigee", "proposals": [proposal()]}))
    transport(monkeypatch, providers, receive)
    providers.configure_provider(tmp_path, {"api_key": "fictive", "project": "proj_synth_a"})
    result = providers.infer(tmp_path, "openai", "gpt-6.2-sol", "grade", payload, [jpeg()])
    legacy, = real_requests
    assert result["result"]["proposals"][0]["points"] == "0.25"
    assert len(legacy["input"]) == 1 and json.loads(user_content(legacy)[0]["text"]) == payload
    assert [m["role"] for m in wire["input"]] == ["developer", "user"]
    assert wire["input"][0]["content"] == [{"type": "input_text", "text": legacy["instructions"]}]
    assert {k: v for k, v in wire.items() if k not in {"input", "prompt_cache_options"}} == {
        k: v for k, v in legacy.items() if k not in {"instructions", "input"}}
    assert wire["prompt_cache_options"] == {"mode": "explicit"}
    breakpoints = [part for message in wire["input"] for part in message["content"]
                   if "prompt_cache_breakpoint" in part]
    assert breakpoints == [user_content(wire)[0]]
    assert breakpoints[0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    shared, variable = logical_parts(wire)
    assert re.fullmatch("[0-9a-f]{64}", shared.pop("variant_scope"))
    rules = shared["structured_reference"]
    evidence = variable["structured_reference"]
    assert set(evidence) == {"absence_checkable", "error_sources"} and not rules.keys() & evidence.keys()
    assert not (shared.keys() & variable.keys()) - {"structured_reference"}
    assert {**shared, **variable, "structured_reference": {**rules, **evidence}} == payload
    assert {"criteria", "question_references", "profile", "structured_reference"} <= shared.keys()
    assert {"regions", "complete", "visual_evidence", "applicable_rules", "copy_id"} <= variable.keys()
    assert [r["question"] for r in shared["question_references"]] == ["3.1", "3.3"]
    assert shared["question_references"][1]["variants"] == "Admettre une preuve graphique ou algébrique."
    assert variable["visual_evidence"][0]["region_id"] in prepared["proof_pages"]
    assert user_content(wire)[-1] == user_content(legacy)[-1] == {
        "type": "input_image", "detail": "high", "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg()).decode()}


def test_scope_changes_and_copy_evidence_boundaries(pilot, body):
    payload = fixture_plan(body)["payload"]
    before = capture(pilot, payload)
    second = deepcopy(payload)
    second["copy_id"] = "9"
    second["regions"][0]["text"] = "Un signe négatif reste ambigu."
    second["structured_reference"]["absence_checkable"] = []
    second["applicable_rules"] = [{"criterion_id": "3.3.1", "instruction": "Règle individuelle fictive."}]
    after = capture(pilot, second)
    assert user_content(before)[0]["text"] == user_content(after)[0]["text"]
    assert user_content(before)[1]["text"] != user_content(after)[1]["text"]
    changed = deepcopy(payload)
    changed["criteria"][0]["rules"] = "Admettre la preuve par récurrence."
    assert logical_parts(capture(pilot, changed))[0] != logical_parts(before)[0]
    variante = capture(pilot, payload, variant="Variante secrète B")
    assert logical_parts(variante)[0]["variant_scope"] != logical_parts(before)[0]["variant_scope"]
    assert "Variante secrète" not in json.dumps(variante, ensure_ascii=False)
    assert capture(pilot, payload, project="proj_synth_b") == before
    assert capture(pilot, payload, model="gpt-6.2-astra")["model"] == "gpt-6.2-astra"
    replay = capture(pilot, dict(reversed(payload.items())))
    assert user_content(replay)[0] == user_content(before)[0]
    changed_image = witness()["images"]
    replaced = capture(pilot, payload, images=changed_image)
    assert user_content(replaced)[:-1] == user_content(before)[:-1]
    assert user_content(replaced)[-1] != user_content(before)[-1]


def test_circuit_format_and_invalid_transport(pilot, providers):
    support = witness()
    legacy = providers._inference_body("openai", "gpt-6.2-sol", CIRCUIT_VERIFY, support["payload"], support["images"])
    assert capture(pilot, support["payload"], kind=CIRCUIT_VERIFY, images=support["images"]) == legacy
    with pytest.raises(TypeError, match="MockTransport"):
        pilot(model="gpt-6.2-sol", kind=CIRCUIT_VERIFY, payload=support["payload"], images=support["images"],
              variant="A", project="proj_synth_a", transport=None)


@pytest.mark.parametrize("model", ["modele-futur", "gpt-6.2-sol-inconnu"])
def test_unknown_model_uses_historical_request(pilot, providers, body, model):
    payload = fixture_plan(body)["payload"]
    legacy = providers._inference_body("openai", model, "grade", payload, [jpeg()])
    assert capture(pilot, payload, model=model) == legacy


def test_gpt6_astra_uses_a_common_boundary_and_preserves_instructions(pilot, providers, body):
    payload = fixture_plan(body)["payload"]
    legacy = providers._inference_body("openai", "gpt-6-astra", "grade", payload, [jpeg()])
    candidate = capture(pilot, payload, model="gpt-6-astra")
    assert candidate["instructions"] == legacy["instructions"]
    assert candidate["prompt_cache_options"] == {"mode": "explicit"}
    assert user_content(candidate)[0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert all("prompt_cache_breakpoint" not in part for part in user_content(candidate)[1:])


@pytest.mark.parametrize("doubt", [False, True], ids=["partial-credit", "critical-ambiguity"])
def test_identical_answers_preserve_proof_and_human_arbitration(pilot, providers, body, monkeypatch, tmp_path, doubt):
    prepared = fixture_plan(body)
    payload = prepared["payload"]
    item = proposal()
    if doubt:
        item.update(contradiction=True, status="a_verifier", points=None,
                    observation="Relire le signe de la borne sur la figure.")
    outcome = {"copy_id": payload["copy_id"], "status": "a_verifier" if doubt else "corrigee", "proposals": [item]}
    def answer(_):
        return httpx.Response(200, json=response(outcome, model="gpt-6.2-sol"))
    transport(monkeypatch, providers, answer)
    providers.configure_provider(tmp_path, {"api_key": "fictive", "project": "proj_synth_a"})
    legacy = providers.infer(tmp_path, "openai", "gpt-6.2-sol", "grade", payload, [jpeg()])
    simulation = pilot(model="gpt-6.2-sol", kind="grade", payload=payload, images=[jpeg()], variant="A",
                       project="proj_synth_a", transport=httpx.MockTransport(answer))
    candidate = providers._parse_inference(simulation.json(), "grade", structured=True)
    assert candidate["result"] == legacy["result"]
    assessment = body["assessment"]
    scores = []
    for result in (legacy, candidate):
        copy = deepcopy(body["copy"])
        proposed, = check_structured_output(assessment, copy, prepared, result["result"])
        validated = check_proposal(assessment, copy, proposed)
        assert validated["region_id"] == "R2" and validated["page_pdf"] == 2
        copy["proposals"][validated["criterion_id"]] = validated
        scores.append(score(assessment, copy))
    assert scores[0] == scores[1]
    assert scores[0]["criterion_states"]["3.3.1"] == "en_attente_arbitrage"
    assert scores[0]["total"] == "0"
    assert float(scores[0]["proposal_score"]["total"]) == (0 if doubt else .25)


def test_ocr_moves_page_ids_after_verbatim_common_references_and_preserves_doubts(pilot, providers, body):
    from atelier.assistance import reading_signals
    from test_providers import reading

    def read_plan(data):
        return plan(None, None, data["copy"]["id"], source={"kind": "read"}, body=data)["payload"]

    payload = read_plan(body)
    image = jpeg()
    old = providers._inference_body("openai", "gpt-6.2-sol", "read", payload, [image])
    assert next(iter(json.loads(user_content(old)[0]["text"]))) == "page_ids"
    new = capture(pilot, payload, kind="read", images=[image])
    shared, private = logical_parts(new)
    shared.pop("variant_scope")
    assert set(shared) == {"profile", "language", "question_ids"}
    assert private == {"page_ids": payload["page_ids"]} and {**shared, **private} == payload
    replacement = capture(pilot, {**payload, "page_ids": ["72", "89"]}, kind="read", images=witness()["images"])
    assert user_content(new)[0] == user_content(replacement)[0]
    assert user_content(new)[0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert all("prompt_cache_breakpoint" not in block for block in user_content(new)[1:])
    assert user_content(new)[-1] == user_content(old)[-1] and user_content(new)[-1] != user_content(replacement)[-1]
    assert new["text"] == old["text"] and new["input"][0]["content"][0]["text"] == old["instructions"]
    outcome = reading()
    outcome["regions"][0].update(page_id="41", kind="formula", text="x = −2", alternatives=["x = +2"])
    simulated = pilot(model="gpt-6.2-sol", kind="read", payload=payload, images=[image], variant="A",
                      project="proj_synth", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response(outcome))))
    region, = providers._parse_inference(simulated.json(), "read")["result"]["regions"]
    assert region["page_id"] == "41" and region["alternatives"] == ["x = +2"]
    assert "critical_symbol" in reading_signals({**region, "unreadable": False}, {"width": 800, "height": 1000, "blank": False})


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6.2-sol", "gpt-6.2-astra"])
def test_normal_ocr_uses_historical_wire_for_supported_models(model, providers, body, monkeypatch, tmp_path):
    from test_providers import reading

    context = plan(None, None, body["copy"]["id"], source={"kind": "read"}, body=body)["payload"]
    captures = []
    def answer(request):
        captures.append(json.loads(request.content))
        return httpx.Response(200, json=response(reading()))
    transport(monkeypatch, providers, answer)
    providers.configure_provider(tmp_path, {"api_key": "fictive", "project": "proj_synth"})
    providers.infer(tmp_path, "openai", model, "read", context, [jpeg()])
    sent, = captures
    assert "instructions" in sent and "prompt_cache_options" not in sent
    assert [message["role"] for message in sent["input"]] == ["user"]
    original, image = user_content(sent)
    assert list(json.loads(original["text"])) == ["page_ids", "profile", "question_ids", "language"]
    assert json.loads(original["text"]) == context and image["detail"] == "high"


def test_personal_redaction_of_a_reference_is_outside_the_shared_prefix(pilot, body):
    for student in ("Camille", "Alex"):
        item = deepcopy(body)
        item["student"] = {"prenom": student}
        item["assessment"]["question_references"]["3.3"]["statement"] = "Camille mesure une longueur."
        item["assessment"]["structured_rubric"]["data"] = {"longueur": "Camille mesure quatre centimètres."}
        context = fixture_plan(item)["payload"]
        shared, variable = logical_parts(capture(pilot, context))
        if student == "Camille":
            assert "question_references" not in shared and "data" not in shared["structured_reference"]
            assert "[masqué]" not in json.dumps(shared, ensure_ascii=False)
            assert "Camille" not in json.dumps([shared, variable], ensure_ascii=False)
            assert variable["question_references"] == context["question_references"]
            assert variable["structured_reference"]["data"] == context["structured_reference"]["data"]
        else:
            assert shared["question_references"] == context["question_references"]
            assert shared["structured_reference"]["data"] == context["structured_reference"]["data"]
