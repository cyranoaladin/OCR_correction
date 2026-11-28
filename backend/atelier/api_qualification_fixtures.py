"""Isolated Responses API fixtures and local checks on their pedagogical outputs."""

from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import re

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont

from . import providers
from .grading import Criterion, check_proposal
from .provider_payload import contract_versions, prompt_and_format, structured_grade
from .qualification_fixtures import CASES
from .store import dump

EVIDENCE = {
    "math": {"M1": "x² = 4", "M2": "x = 2 ou x = −2"},
    "python": {"P1": "n * n", "P2": "return n * n"},
}
VERIFY_FIXTURE = "math-verification"
STRUCTURED_FIXTURE = "math-structured-rubric"
VERIFY_EXPECTED = {"V1": "1", "V2": "0.5"}
VERIFY_EVIDENCE = {"V1": "x² = 9", "V2": "x = 3"}
VERIFY_INPUT = {
    "profile": "Première EDS mathématiques", "subject": "Résoudre x² − 9 = 0 dans ℝ.",
    "reference": "On obtient x² = 9, puis x = −3 ou x = 3.",
    "criteria": [
        {"id": "V1", "question": "Q1", "label": "Isoler x²", "max": "1"},
        {"id": "V2", "question": "Q1", "label": "Énoncer les deux racines", "max": "1", "step": "0.5",
         "rules": "Attribuer 0,5 point à chaque racine correcte effectivement donnée."},
    ],
    "regions": [{"id": "R1", "question": "Q1", "kind": "formula", "text": "x² − 9 = 0\nx² = 9\nx = 3"}],
    "complete": True,
}
FEEDBACK_COPY = "api-fictive-python-partial"
FEEDBACK_INPUT = {"copy_id": FEEDBACK_COPY, "language": "fr", "observations": [
    {"criterion_id": "P1", "question": "Q1", "region_id": "R1", "text": "    return n + n",
     "motive": "Un résultat est renvoyé, mais l’addition donne le double et non le carré.",
     "points": "0.5", "max": "1", "label": "Carré calculé pour toute entrée entière"},
    {"criterion_id": "P2", "question": "Q1", "region_id": "R1", "text": "    return n + n",
     "motive": "L’instruction de retour appartient au bloc indenté.", "points": "1", "max": "1",
     "label": "Bloc de fonction correctement indenté"},
]}


def _digest(raw):
    return sha256(raw).hexdigest()


def _render(literal):
    image = Image.new("RGB", (1200, 480), "white")
    font = ImageFont.truetype("DejaVuSansMono.ttf", size=58)
    ImageDraw.Draw(image).multiline_text((66, 86), literal, fill="#141720", font=font, spacing=20)
    with BytesIO() as output:
        image.save(output, format="JPEG", quality=95, subsampling=0)
        return output.getvalue()


def fixture_inputs(fixture, kind):
    if fixture == STRUCTURED_FIXTURE and kind in {"grade", "verify"}:
        return {**VERIFY_INPUT, "copy_id": "api-fictive-bareme-json", "regions": [
            {**region, "page_pdf": 1} for region in VERIFY_INPUT["regions"]], "structured_reference": {
            "reference_version": 1, "rules": ["Un crédit partiel vaut exactement 0,5 point pour une seule racine."],
            "data": [{"label": "nombres", "text": "Les solutions sont cherchées dans les réels."}],
            "allow_cross_question_evidence": False,
            "absence_checkable": [], "error_sources": [{"id": item["id"], "question": item["question"]}
                                                       for item in VERIFY_INPUT["criteria"]],
        }}, []
    if (fixture, kind) == (VERIFY_FIXTURE, "verify"):
        return VERIFY_INPUT, []
    if (fixture, kind) == ("python-partial", "feedback"):
        return FEEDBACK_INPUT, []
    if fixture not in CASES or kind not in {"read", "grade"}:
        raise providers.ProviderError("invalid_input", "Le cas fictif de qualification API est inconnu.")
    case = CASES[fixture]
    if kind == "read":
        return {"page_ids": [f"api-fictive-{fixture}"], "profile": case["profile"],
                "question_ids": ["Q1"], "language": "fr"}, [_render(case["literal"])]
    region_kind = "formula" if fixture == "math" else "code"
    return {"profile": case["profile"], "subject": case["subject"], "reference": case["reference"],
            "criteria": [item.copy() for item in case["rubric"]],
            "regions": [{"id": "R1", "question": "Q1", "kind": region_kind, "text": case["literal"]}],
            "complete": True}, []


def fixture_manifest(fixture, kind):
    payload, images = fixture_inputs(fixture, kind)
    prompt, schema = prompt_and_format(kind, structured=structured_grade(kind, payload))
    if fixture in {VERIFY_FIXTURE, STRUCTURED_FIXTURE}:
        oracle = [VERIFY_EXPECTED, VERIFY_EVIDENCE]
    elif fixture in CASES:
        oracle = [CASES[fixture], EVIDENCE[fixture]]
    else:
        oracle = [FEEDBACK_COPY, "P1", "P2"]
    return {"fixture": fixture, "kind": kind, "payload": payload,
            "image_sha256": _digest(images[0]) if images else None,
            "oracle_sha256": _digest(dump(oracle).encode()),
            "prompt_sha256": _digest(prompt.encode()), "schema_sha256": _digest(dump(schema).encode())}


REVIEWS = {
    "read": ("Examinez le support fictif et le périmètre avant de lancer l’essai.",
             "Comparez le résultat au texte du support. L’oracle local vérifie la lecture avant la correction du même témoin."),
    "grade": ("Relisez les références et la règle de crédit affichées avant lancement.",
              "Examinez les propositions, les citations et les écarts avec la grille de référence."),
    "verify": ("Relisez le périmètre de la seconde analyse et sa référence pédagogique avant lancement.",
               "Comparez les propositions aux preuves et à la référence. L’arbitrage pédagogique reste humain."),
    "feedback": ("Examinez les décisions et les preuves figées qui alimentent la rédaction.",
                 "Relisez les annotations, l’appréciation et le bilan. En usage réel, les textes retenus sont validés séparément."),
}


def case_details(manifest):
    """Description locale des données fictives effectivement prévues au prévol."""
    kind, fixture, payload = (manifest[key] for key in ("kind", "fixture", "payload"))
    prompt_version, schema_version = contract_versions(structured_grade(kind, payload))
    before, after = REVIEWS[kind]
    references, expected = [], []
    if kind == "read":
        support_id, = payload["page_ids"]
        text = CASES[fixture]["literal"]
        support_type = "image"
    elif kind == "feedback":
        support_id = payload["copy_id"]
        text = payload["observations"][0]["text"]
        support_type = "decisions"
        references = [{"role": f"Décision {item['criterion_id']}",
                       "text": f"{item['points']}/{item['max']} · {item['label']}\n{item['motive']}"}
                      for item in payload["observations"]]
    else:
        support_id = payload.get("copy_id", f"api-fictive-{fixture}")
        text = "\n".join(region["text"] for region in payload["regions"])
        support_type = "transcription"
        references = [{"role": "Sujet fictif", "text": payload["subject"]},
                      {"role": "Corrigé fictif", "text": payload["reference"]}]
        references.extend({"role": f"Critère {item['id']}", "text": "\n".join(filter(None, (
            f"{item['label']} · maximum {item['max']} point(s)", item.get("rules"),
        )))} for item in payload["criteria"])
        if fixture in {VERIFY_FIXTURE, STRUCTURED_FIXTURE}:
            points, evidence = VERIFY_EXPECTED, VERIFY_EVIDENCE
        else:
            points, evidence = CASES[fixture]["expected_points"], EVIDENCE[fixture]
        expected = [{"criterion_id": key, "points": value, "quote": evidence[key]} for key, value in points.items()]
        if fixture == STRUCTURED_FIXTURE:
            references.extend({"role": "Règle générale du barème JSON", "text": rule}
                              for rule in payload["structured_reference"]["rules"])
            references.extend({"role": "Donnée pédagogique", "text": f"{item['label']} · {item['text']}"}
                              for item in payload["structured_reference"]["data"])
    return {"support": {"id": support_id, "kind": support_type, "text": text,
                        "sha256": manifest["image_sha256"] or _digest(dump(payload).encode())},
            "references": references, "expected": expected,
            "reference_version": payload.get("structured_reference", {}).get("reference_version"),
            "reference_sha256": _digest(dump(references).encode()) if references else None,
            "review": {"before": before, "after": after},
            "prompt_version": prompt_version, "schema_version": schema_version,
            **{key: manifest[key] for key in ("oracle_sha256", "prompt_sha256", "schema_sha256")}}


def _read_matches(fixture, payload, outcome):
    regions = outcome["regions"]
    by_source = all(item["page_id"] == payload["page_ids"][0] and item["question"] in {None, "Q1"}
                    and item["text"] and not (item["crossed_out"] or item["margin"] or item["continued"])
                    for item in regions)
    if not regions or not by_source:
        return False
    if fixture == "python" and any(item["kind"] != "code" for item in regions):
        return False
    if fixture == "math" and not any(item["kind"] == "formula" for item in regions):
        return False
    actual = "\n".join(item["text"] for item in regions)
    expected = CASES[fixture]["literal"]
    if fixture == "python":
        return [line.rstrip() for line in actual.strip("\n").splitlines()] == expected.splitlines()
    actual = "".join(actual.split()).replace("-", "−")
    actual = re.sub(r"\^(?:\{2\}|2)", "²", actual)
    return actual == "".join(expected.split())


def _points_match(payload, outcome, expected, evidence):
    proposals = outcome["proposals"]
    keys = [item["criterion_id"] for item in proposals]
    if len(keys) != len(expected) or set(keys) != expected.keys():
        return False
    assessment = {"rubric": [Criterion.model_validate(item).model_dump() for item in payload["criteria"]]}
    copy = {"complete": True, "regions": [{**item, "validated": True, "page_id": 1} for item in payload["regions"]]}
    if "structured_reference" in payload:
        if outcome.get("copy_id") != payload["copy_id"] or outcome.get("status") != "corrigee":
            return False
        if any(item.get("erreur_source") for item in proposals):
            return False
        assessment["structured_rubric"] = {"format_version": "fixture"}
        copy["page_ids"] = [1]
    for proposal in proposals:
        key = proposal["criterion_id"]
        if not proposal["region_id"] or not proposal["quote"] or evidence[key] not in proposal["quote"]:
            return False
        try:
            checked = check_proposal(assessment, copy, proposal)
        except HTTPException:
            return False
        if checked["points"] is None or Decimal(checked["points"]) != Decimal(expected[key]):
            return False
    return True


def _grade_matches(fixture, payload, outcome):
    return _points_match(payload, outcome, CASES[fixture]["expected_points"], EVIDENCE[fixture])


def _verify_matches(_fixture, payload, outcome):
    return _points_match(payload, outcome, VERIFY_EXPECTED, VERIFY_EVIDENCE)


def _feedback_matches(fixture, payload, outcome):
    from .feedback import validate_drafts

    validate_drafts(payload, outcome)
    return bool(outcome["appreciation"] and outcome["summary"]
                and any(annotation["criterion_id"] == "P1" for annotation in outcome["annotations"]))


def require_reviewed_read(conn, entry):
    """The canonical fictitious transcription is usable after its optical check."""
    parent = conn.execute("SELECT * FROM job WHERE id=?", (entry.get("qualification_read_job"),)).fetchone()
    if parent is None or parent["state"] != "succeeded" or not parent["result"]:
        raise HTTPException(409, "La lecture fictive correspondante n’a pas réussi sa revue de référence.")
    from .store import load

    result, source = load(parent["result"]), load(parent["payload"])
    if (parent["kind"] != "qualify_read" or parent["provider"] != "openai"
            or source.get("identity") != entry["identity"] or source.get("fixture") != entry["fixture"]
            or not result.get("pedagogical_validated")
            or not _read_matches(entry["fixture"], source["fixture_manifest"]["payload"], result["result"])):
        raise HTTPException(409, "La preuve de lecture fictive ne correspond pas à cette correction.")


def run_fixture(store, job, identity, fixture, *, before_request=None):
    kind = job["kind"].rsplit("_", 1)[-1]
    if job["provider"] != "openai" or not identity:
        raise providers.ProviderError("invalid_input", "Cette qualification exige la connexion OpenAI API prévue.")
    payload, images = fixture_inputs(fixture, kind)
    image_hashes = [_digest(image) for image in images]
    try:
        result = providers.infer(store.config, "openai", job["model"], kind, payload, images,
                                 expected_identity=identity, before_request=before_request)
    except providers.ProviderError as failure:
        failure.details.update(fixture=fixture, image_hashes=image_hashes)
        raise
    if result is None:
        return None
    criterion = (_verify_matches if fixture == STRUCTURED_FIXTURE else
                 {"read": _read_matches, "grade": _grade_matches, "feedback": _feedback_matches,
                  "verify": _verify_matches}[kind])
    usage = result["usage"]
    try:
        passes_oracle = criterion(fixture, payload, result["result"])
    except providers.ProviderError:
        passes_oracle = False
    accepted = (passes_oracle and bool(result["model"]) and bool(result["response_id"])
                and usage is not None and {"input_tokens", "output_tokens"} <= usage.keys())
    result.update(fixture=fixture, image_hashes=image_hashes, pedagogical_validated=accepted)
    if not accepted:
        failure = providers.ProviderError("invalid_response",
            "Le résultat ne satisfait pas le cas fictif de qualification API ou son reçu est incomplet.",
            usage=usage, request_id=result.get("request_id"), http_status=result.get("http_status"),
            consumption_unknown=usage is None)
        failure.details.update(result)
        raise failure
    return result
