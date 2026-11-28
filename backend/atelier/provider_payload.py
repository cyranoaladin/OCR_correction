"""Versioned inference contracts shared by both OpenAI transports."""

from pathlib import Path
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .provider_storage import ProviderError

PROMPT_VERSION = "1.1"
SCHEMA_VERSION = "1.1"
STRUCTURED_GRADE_VERSION = "1.0-json"
CIRCUIT_VERIFY = "circuit_verify_blind"
PROMPT_FILES = {"read": "1.1", "grade": "1.0", "verify": "1.0", "feedback": "1.0", "student_summary": "1.0",
                CIRCUIT_VERIFY: "1.0"}
PROMPTS = Path(__file__).with_name("prompts")
ShortText = Annotated[str, StringConstraints(max_length=1000)]
LongText = Annotated[str, StringConstraints(max_length=20000)]
Reference = Annotated[str, StringConstraints(min_length=1, max_length=140)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Region(StrictModel):
    page_id: Reference
    box: list[float] = Field(min_length=4, max_length=4)
    kind: Literal["text", "formula", "code", "table", "graph", "figure", "mixed"]
    text: LongText | None
    presentation: Annotated[str, StringConstraints(max_length=5000)] | None
    question: Reference | None
    issue: ShortText | None
    impact: int = Field(ge=0, le=3)
    alternatives: list[ShortText] = Field(max_length=12)
    crossed_out: bool
    margin: bool
    continued: bool

    @model_validator(mode="after")
    def check_box(self):
        x, y, width, height = self.box
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < width <= 1 and 0 < height <= 1
                and x + width <= 1 and y + height <= 1):
            raise ValueError("Les coordonnées doivent rester dans la page source.")
        return self


class Reading(StrictModel):
    regions: list[Region] = Field(max_length=500)


class Proposal(StrictModel):
    criterion_id: Reference
    points: Annotated[str, StringConstraints(pattern=r"^(0|[1-9][0-9]*)(\.[0-9]{1,6})?$", max_length=30)] | None
    region_id: Reference | None
    quote: ShortText | None
    observation: ShortText
    contradiction: bool

    @model_validator(mode="after")
    def check_contradiction(self):
        if self.contradiction and self.points is not None:
            raise ValueError("Une contradiction de lecture doit laisser les points en attente.")
        if self.quote is not None and self.region_id is None:
            raise ValueError("Une citation doit identifier la région source.")
        return self


class Grading(StrictModel):
    proposals: list[Proposal] = Field(max_length=500)


class StructuredProposal(Proposal):
    status: Literal["valide", "partiel", "incorrect", "non_traite", "a_verifier"]
    page_pdf: int | None = Field(ge=1)
    erreur_source: Reference | None


class StructuredGrading(StrictModel):
    copy_id: Reference
    status: Literal["corrigee", "a_verifier"]
    proposals: list[StructuredProposal] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def completion_matches_proposals(self):
        pending = any(item.status == "a_verifier" or item.points is None for item in self.proposals)
        if (self.status == "a_verifier") != pending:
            raise ValueError("Le statut du périmètre doit correspondre aux critères indécidables.")
        return self


DraftText = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class DraftEvidence(StrictModel):
    criterion_id: Reference
    question: Reference
    region_id: Reference
    quote: DraftText


class DraftAnnotation(DraftEvidence):
    text: DraftText


class DraftNarrative(StrictModel):
    text: DraftText
    evidence: list[DraftEvidence] = Field(min_length=1, max_length=20)


class Feedback(StrictModel):
    copy_id: Reference
    annotations: list[DraftAnnotation] = Field(max_length=40)
    appreciation: DraftNarrative | None
    summary: DraftNarrative | None


class FeedbackObservation(StrictModel):
    criterion_id: Reference
    question: Reference
    region_id: Reference
    text: LongText
    motive: Annotated[str, StringConstraints(max_length=4000)]
    points: Annotated[str, StringConstraints(max_length=30)]
    max: Annotated[str, StringConstraints(max_length=30)]
    label: ShortText


class FeedbackContext(StrictModel):
    copy_id: Reference
    language: Literal["fr"]
    observations: list[FeedbackObservation] = Field(min_length=1, max_length=500)


class SummaryEvidence(StrictModel):
    observation_id: Reference
    result: Literal["complete", "partial"]


class SummarySection(StrictModel):
    text: DraftText
    evidence: list[SummaryEvidence] = Field(min_length=1, max_length=12)


class StudentSummary(StrictModel):
    sections: list[SummarySection] = Field(min_length=1, max_length=5)


class SummaryObservation(SummaryEvidence):
    assessment: Reference
    date: Reference
    profile: ShortText
    variant: Reference
    question: Reference
    criterion: ShortText
    skill: ShortText
    difficulty: Reference | None
    error_kind: Reference | None
    proof_kind: Literal["write", "oral"]
    adapted: bool


class SummaryContext(StrictModel):
    language: Literal["fr"]
    observations: list[SummaryObservation] = Field(min_length=2, max_length=150)


class CircuitCriterion(StrictModel):
    id: Reference
    unites: int | None = Field(ge=0)
    statut: Literal["valide", "partiel", "incorrect", "non_traite", "a_verifier"]
    preuve: ShortText | None
    page_pdf: int | None = Field(ge=1)


class CircuitVerification(StrictModel):
    criteres: list[CircuitCriterion] = Field(min_length=1, max_length=500)


SCHEMAS = {"read": Reading, "grade": Grading, "verify": Grading, "feedback": Feedback, "student_summary": StudentSummary,
           CIRCUIT_VERIFY: CircuitVerification}

READ_KEYS = {"page_id", "page_ids", "pages", "region_ids", "regions", "profile",
             "question_ids", "hints", "language"}
PAGE_KEYS = {"id", "page_id", "width", "height", "position", "rotation"}
REGION_KEYS = {"id", "region_id", "page_id", "box", "kind", "question", "question_id"}
PRIVATE_KEYS = {"student", "student_id", "identity", "nom", "prenom", "name",
                "first_name", "last_name", "email", "class_name", "history", "past_grades"}


def _field_present(value, rejected):
    if isinstance(value, list):
        return any(_field_present(item, rejected) for item in value)
    if isinstance(value, dict):
        return any(key.casefold() in rejected or _field_present(child, rejected)
                   for key, child in value.items())
    return False


def validate_payload(kind, payload):
    if kind not in SCHEMAS:
        raise ProviderError("invalid_input", "Traitement IA inconnu.")
    if not isinstance(payload, dict) or _field_present(payload, PRIVATE_KEYS):
        raise ProviderError("invalid_input", "Le contexte contient un champ d'identité ou d'historique.")
    if kind == CIRCUIT_VERIFY and set(payload) != {"subject", "correction", "instructions", "questions", "page_numbers", "unite_en_points"}:
        raise ProviderError("invalid_input", "Le contexte de vérification du circuit est invalide.")
    if kind in {"feedback", "student_summary"}:
        contract = FeedbackContext if kind == "feedback" else SummaryContext
        try:
            contract.model_validate(payload)
        except ValueError:
            raise ProviderError("invalid_input", "Contexte non admissible pour les brouillons pédagogiques.") from None
    if kind == "read":
        if set(payload) - READ_KEYS:
            raise ProviderError("invalid_input", "Contexte interdit pour la lecture indépendante.")
        for key, allowed in (("pages", PAGE_KEYS), ("regions", REGION_KEYS)):
            if key in payload and (not isinstance(payload[key], list) or any(
                not isinstance(entry, dict) or set(entry) - allowed
                or any(type(value) not in {str, int, float, type(None)}
                       and not (field == "box" and isinstance(value, list)
                                and len(value) == 4 and all(type(number) in {int, float} for number in value))
                       for field, value in entry.items())
                for entry in payload[key]
            )):
                raise ProviderError("invalid_input", "Contexte interdit pour la lecture indépendante.")
        for key in READ_KEYS - {"pages", "regions"}:
            if isinstance(payload.get(key), (list, dict)) and (
                not isinstance(payload[key], list) or any(type(part) not in {str, int} for part in payload[key])
            ):
                raise ProviderError("invalid_input", "Le contexte de lecture doit rester descriptif.")


def _portable_schema(value):
    if isinstance(value, list):
        return [_portable_schema(item) for item in value]
    if isinstance(value, dict):
        omitted = {"title", "minLength", "maxLength", "pattern", "minItems", "maxItems",
                   "minimum", "maximum"}
        return {key: _portable_schema(item) for key, item in value.items() if key not in omitted}
    return value


def structured_grade(kind, payload):
    return kind in {"grade", "verify"} and "structured_reference" in payload


def contract_versions(structured=False):
    return ((STRUCTURED_GRADE_VERSION, STRUCTURED_GRADE_VERSION) if structured
            else (PROMPT_VERSION, SCHEMA_VERSION))


def prompt_and_format(kind, *, structured=False):
    prompt = (PROMPTS / f"{kind.replace('_', '-')}-v{PROMPT_FILES[kind]}.txt").read_text(encoding="utf-8").strip()
    if structured:
        prompt += "\n" + (PROMPTS / "structured-grade-v1.0.txt").read_text(encoding="utf-8").strip()
    schema = _portable_schema((StructuredGrading if structured else SCHEMAS[kind]).model_json_schema())
    _, version = contract_versions(structured)
    version = version.replace(".", "_").replace("-", "_")
    return prompt, {"type": "json_schema", "name": f"atelier_{kind}_v{version}",
                    "schema": schema, "strict": True}


def contract_fingerprint(kind, *, structured=False):
    contract = json.dumps(prompt_and_format(kind, structured=structured), ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(contract).hexdigest()
