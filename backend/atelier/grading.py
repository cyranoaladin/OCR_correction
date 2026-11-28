import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from .feedback import proposal_warnings

IDENTIFIER = r"^[\w.-]{1,120}$"
DECIMAL = re.compile(r"^\d{1,6}(?:[.,]\d{1,6})?$")


def decimal(value):
    if not isinstance(value, str) or not DECIMAL.fullmatch(value):
        raise HTTPException(422, "Nombre décimal positif attendu, avec six décimales au maximum.")
    return Decimal(value.replace(",", "."))


def display(value):
    return format(value, "f")


class Criterion(BaseModel):
    id: str = Field(pattern=IDENTIFIER)
    question: str = Field(min_length=1, max_length=180)
    label: str = Field(min_length=1, max_length=1000)
    max: str
    step: str = "0.25"
    values: list[str] = Field(default_factory=list, max_length=50)
    rules: str = Field(default="", max_length=5000)
    dependencies: list[str] = Field(default_factory=list, max_length=40)
    incompatible: list[str] = Field(default_factory=list, max_length=40)
    skill: str = Field(default="", max_length=300)
    objective_id: str | None = Field(default=None, pattern=IDENTIFIER, exclude_if=lambda value: value is None)
    pap_spelling: bool = Field(default=False, exclude_if=lambda value: not value)
    evidence_mode: Literal["oral"] | None = Field(default=None, exclude_if=lambda value: value is None)
    bonus: bool = False


class RubricInput(BaseModel):
    version: int = Field(ge=1)
    subject: str = Field(default="", max_length=100_000)
    reference: str = Field(default="", max_length=100_000)
    rubric: list[Criterion] = Field(max_length=200)
    rounding: str = "0.25"
    expected_maximum: str | None = None


class Region(BaseModel):
    id: str = Field(pattern=IDENTIFIER)
    page_id: int = Field(ge=1)
    box: list[float] = Field(min_length=4, max_length=4)
    text: str = Field(default="", max_length=50_000)
    presentation: str = Field(default="", max_length=5000)
    presentation_disputed: bool = False
    kind: Literal["text", "formula", "code", "table", "figure", "graph", "mixed"] = "text"
    question: str = Field(default="", max_length=180)
    issue: str | None = Field(default=None, max_length=1500)
    impact: int = Field(default=0, ge=0, le=5)
    alternatives: list[str] = Field(default_factory=list, max_length=25)
    validated: bool = False
    resolution: str = Field(default="", max_length=1500)
    continuation: str | None = None
    crossed_out: bool = False
    variant_id: int | None = Field(default=None, ge=1)
    margin: bool = False
    continued: bool = False
    unreadable: bool = False
    criterion_ids: list[str] = Field(default_factory=list, max_length=100)
    contradiction: bool = False
    draft: bool = False
    checked_box: bool = False
    arrow_to: str | None = Field(default=None, pattern=IDENTIFIER)
    doubt_signals: list[Literal["low_resolution", "almost_blank", "omitted_region", "read_divergence", "critical_symbol",
                               "structure", "reported_doubt", "pedagogical_impact",
                               "numeric_inconsistency"]] = Field(default_factory=list, max_length=9)

    @model_validator(mode="after")
    def reading_status(self):
        if self.unreadable and self.validated:
            raise ValueError("Une région illisible reste en attente.")
        return self

    @field_validator("box")
    @classmethod
    def valid_box(cls, box):
        if not valid_box(box):
            raise ValueError("Rectangle hors page.")
        return box


def valid_box(box):
    x, y, width, height = box
    return 0 <= x < 1 and 0 <= y < 1 and 0 < width <= 1 and 0 < height <= 1 and x + width <= 1.00000001 and y + height <= 1.00000001


class Annotation(BaseModel):
    id: str = Field(pattern=IDENTIFIER)
    region_id: str = Field(pattern=IDENTIFIER)
    text: str = Field(min_length=1, max_length=12_000)
    visible: bool = True
    criterion_id: str | None = None
    kind: str = "méthode"
    highlight: bool = False
    margin_position: float | None = Field(default=None, ge=0, le=1)


class Mask(BaseModel):
    page_id: int = Field(ge=1)
    approved: bool = False
    boxes: list[list[float]] = Field(default_factory=list, max_length=100)

    @field_validator("boxes")
    @classmethod
    def valid_boxes(cls, boxes):
        if any(len(box) != 4 or not valid_box(box) for box in boxes):
            raise ValueError("Rectangle de masquage hors page.")
        return boxes


class DecisionInput(BaseModel):
    version: int = Field(ge=1)
    criterion_id: str = Field(pattern=IDENTIFIER)
    points: str | None = None
    region_id: str | None = None
    oral_evidence_version: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)
    motive: str = Field(default="", max_length=4000)
    neutralized: bool = False
    error_kind: Literal["concept", "calculation", "strategy", "justification", "interpretation", "instructions"] | None = None


def validate_rubric(payload):
    criteria = {item.id: item for item in payload.rubric}
    if len(criteria) != len(payload.rubric):
        raise HTTPException(422, "Un identifiant de critère apparaît plusieurs fois.")
    maximum = Decimal(0)
    for item in criteria.values():
        limit, step = decimal(item.max), decimal(item.step)
        if limit <= 0 or step <= 0 or (not item.values and limit % step):
            raise HTTPException(422, f"Maximum et pas incompatibles pour {item.id}.")
        values = [decimal(value) for value in item.values]
        if any(value > limit for value in values) or len(values) != len(set(values)):
            raise HTTPException(422, f"Points autorisés incorrects pour {item.id}.")
        if set(item.dependencies + item.incompatible) - criteria.keys() or item.id in item.dependencies + item.incompatible:
            raise HTTPException(422, f"Dépendance ou incompatibilité invalide pour {item.id}.")
        if not item.bonus:
            maximum += limit
    frontier = {key: set(item.dependencies) for key, item in criteria.items()}
    while frontier:
        roots = {key for key, deps in frontier.items() if not deps}
        if not roots:
            raise HTTPException(422, "Le barème contient une dépendance circulaire.")
        frontier = {key: deps - roots for key, deps in frontier.items() if key not in roots}
    if payload.expected_maximum is not None and decimal(payload.expected_maximum) != maximum:
        raise HTTPException(422, f"Le total annoncé est différent de {display(maximum)}.")
    increment = decimal(payload.rounding)
    if increment <= 0 or increment > 1 or Decimal(20) % increment:
        raise HTTPException(422, "L’arrondi doit être un pas positif divisant 20, inférieur ou égal à 1.")


def criterion(assessment, key):
    for item in assessment["rubric"]:
        if item["id"] == key:
            return item
    raise HTTPException(422, f"Critère inconnu : {key}.")


def check_points(item, points):
    if points is None:
        return None
    value = decimal(points)
    maximum = decimal(item["max"])
    values = item.get("values")
    valid = value in {decimal(allowed) for allowed in values} if values else value % decimal(item.get("step", "0.25")) == 0
    if value > maximum or not valid:
        raise HTTPException(422, f"Points hors barème ou pas incorrect pour {item['id']}.")
    return display(value)


def dependent(assessment, keys):
    keys = set(keys)
    references = assessment.get("question_references", {})
    while True:
        questions = {item["question"] for item in assessment["rubric"] if item["id"] in keys}
        expanded = keys.union(item["id"] for item in assessment["rubric"]
                              if keys.intersection(item.get("dependencies", ()))
                              or questions.intersection(references.get(item["question"], {}).get("dependencies", ())))
        if expanded == keys:
            return keys
        keys = expanded


def region_criteria(assessment, region):
    question = region.get("question", "")
    possible = {item["id"] for item in assessment["rubric"] if question in ("", item["question"])
                and item.get("evidence_mode") != "oral"}
    selected = set(region.get("criterion_ids", []))
    return (possible & selected) or possible


def validate_region_links(assessment, regions):
    by_id = {region["id"]: region for region in regions}
    for region in regions:
        declared = region.get("criterion_ids", [])
        if len(set(declared)) != len(declared) or (set(declared) - region_criteria(assessment, {**region, "criterion_ids": []})):
            raise HTTPException(422, "Un critère de la région est inconnu ou appartient à une autre question.")
        arrow = region.get("arrow_to")
        if arrow and (arrow not in by_id or arrow == region["id"]):
            raise HTTPException(422, "La flèche doit viser une autre région de la copie.")
        origin = region
        visited = {region["id"]}
        while target := origin.get("continuation"):
            if target in visited or target not in by_id:
                raise HTTPException(422, "Le lien de continuation est introuvable ou circulaire.")
            visited.add(target)
            origin = by_id[target]
            if region["question"] and origin["question"] and region["question"] != origin["question"]:
                raise HTTPException(422, "Une continuation doit concerner la même question.")


def blocked(assessment, copy):
    doubtful = [region for region in copy["regions"]
                if region.get("contradiction") or region.get("unreadable")
                or (not region["validated"] and (not region.get("issue") or region.get("impact", 0) > 0))]
    keys = set().union(*(region_criteria(assessment, region) for region in doubtful))
    for gap in copy.get("pagination_gaps", []):
        questions = gap["questions"]
        keys.update(item["id"] for item in assessment["rubric"] if item.get("evidence_mode") != "oral"
                    and (not questions or item["question"] in questions))
    return dependent(assessment, keys)


def reference_blocked(assessment):
    metadata = assessment.get("structured_rubric")
    if not metadata:
        return set()
    questions = set(metadata.get("blocked_questions", []))
    references = assessment.get("question_references", {})
    return dependent(assessment, {item["id"] for item in assessment["rubric"]
                                 if item["question"] in questions or not all(
                                     references.get(item["question"], {}).get(field, "").strip()
                                     for field in ("statement", "reference"))})


def anchored_criteria(assessment, copy, region_ids):
    if not assessment.get("structured_rubric"):
        return set()
    return {key for category in ("decisions", "proposals") for key, record in copy.get(category, {}).items()
            if record.get("region_id") in region_ids}


def assembled_proof(page):
    return {"page_pdf": page["position"] + 1, "page_id": page["id"], "source_file_id": page["file_id"],
            "source_page": page["number"], "digest": page["digest"]}


def validated_code(copy, region_id):
    return next((region["text"] for region in copy["regions"] if region["id"] == region_id
                 and region.get("kind") == "code" and region["validated"] and not (region.get("contradiction")
                 or region.get("unreadable") or region.get("crossed_out"))), None)


def same_question_evidence(item, region):
    scoped = region.get("criterion_ids", [])
    return region["question"] in ("", item["question"]) and (not scoped or item["id"] in scoped)


def linked_evidence(assessment, copy, rubric):
    if not (assessment.get("structured_rubric") or {}).get("allow_cross_question_evidence"):
        return set()
    regions = {region["id"]: region for region in copy["regions"] if region.get("validated")
               and not any(region.get(key) for key in ("unreadable", "contradiction", "crossed_out"))}
    queue = [region for region in regions.values() if any(same_question_evidence(item, region) for item in rubric)]
    reached = set()
    while queue:
        region = queue.pop()
        for key in ("arrow_to", "continuation"):
            target = region.get(key)
            if target in regions and target not in reached:
                reached.add(target)
                queue.append(regions[target])
    return reached


def written_evidence_matches(assessment, copy, item, region):
    if same_question_evidence(item, region):
        return True
    if not assessment or not assessment.get("structured_rubric"):
        return False
    return (region["id"] in linked_evidence(assessment, copy, [item])
            or item["id"] in dependent(assessment, region_criteria(assessment, region) - {item["id"]}))


def absence_checkable(assessment, copy, item):
    pages = set(copy.get("page_ids", []))
    if (not pages or not copy["complete"] or copy.get("attendance") != "present"
            or not copy.get("student_id") or copy.get("pagination_gaps") or copy.get("pagination_warnings")):
        return False
    reviewed = set(copy.get("blank_page_ids", []))
    for region in copy["regions"]:
        if region["page_id"] not in pages or not region.get("validated") or any(
            region.get(key) for key in ("unreadable", "contradiction", "presentation_disputed")
        ):
            return False
        reviewed.add(region["page_id"])
        if not region.get("crossed_out") and written_evidence_matches(assessment, copy, item, region):
            return False
    return reviewed == pages


def corroborate(copy, item, points, region_id, quote="", motive="", *, assessment=None):
    structured = bool(assessment and assessment.get("structured_rubric"))
    if region_id:
        for region in copy["regions"]:
            if region["id"] == region_id:
                if (not region["validated"] or region.get("unreadable")
                        or (structured and (region.get("contradiction") or (points is not None and region.get("crossed_out"))))
                        or not written_evidence_matches(assessment, copy, item, region)
                        or (quote and quote not in region["text"])):
                    break
                return region
        raise HTTPException(422, "Preuve introuvable, non validée ou incompatible avec la question.")
    if points is not None:
        if structured:
            absent = absence_checkable(assessment, copy, item)
        else:
            visible = any(same_question_evidence(item, region) and not region.get("crossed_out")
                          for region in copy["regions"])
            absent = copy["complete"] and copy.get("attendance", "present") == "present" and not visible
        if decimal(points) != 0 or not absent or not motive.strip():
            raise HTTPException(422, "Sélectionnez une région validée. Une réponse absente exige des pages complètes et un motif.")
    return None


def check_structured_proof(assessment, copy, item, proposal, points, region):
    value = decimal(points) if points is not None else None
    if value is None:
        status = "a_verifier"
    elif value == decimal(item["max"]):
        status = "valide"
    elif value > 0:
        status = "partiel"
    else:
        status = "incorrect" if region else "non_traite"
    if proposal.get("status") != status:
        raise HTTPException(422, f"Le statut du critère {item['id']} ne correspond pas aux points ou à la preuve.")
    page_ids = copy.get("page_ids", [])
    if region and region["page_id"] not in page_ids:
        raise HTTPException(422, "La preuve ne se trouve plus sur une page assemblée dans la copie.")
    page = page_ids.index(region["page_id"]) + 1 if region else None
    if proposal.get("page_pdf") != page:
        raise HTTPException(422, "Le numéro physique ne correspond pas à la page de la région.")
    if source := proposal.get("erreur_source"):
        if source == item["id"] or not region or value is None or source in reference_blocked(assessment):
            raise HTTPException(422, f"Origine de la propagation non admissible pour {item['id']}.")
        criterion(assessment, source)


def check_proposal(assessment, copy, proposal):
    item = criterion(assessment, proposal["criterion_id"])
    if item.get("evidence_mode") == "oral":
        raise HTTPException(422, "Un critère oral exige un constat et une décision de l’enseignant.")
    points = check_points(item, proposal["points"])
    if proposal.get("contradiction") and (points is not None or not proposal.get("region_id")):
        raise HTTPException(422, "Une contradiction exige une région et des points en attente.")
    region = corroborate(copy, item, points, proposal.get("region_id"), proposal.get("quote") or "",
                         motive=proposal.get("observation") or "", assessment=assessment)
    if assessment.get("structured_rubric"):
        check_structured_proof(assessment, copy, item, proposal, points, region)
    warnings = proposal_warnings(proposal.get("observation") or "", points, region)
    if warnings:
        raise HTTPException(422, warnings[0])
    if points is not None and not proposal.get("quote") and region and region.get("kind", "text") not in {"figure", "graph", "table"}:
        raise HTTPException(422, "La proposition doit citer un extrait exact de la lecture validée.")
    return {**proposal, "points": points}


def normalized_grade(points, maximum, increment):
    steps = Fraction(min(maximum, points) * 20) / Fraction(maximum * increment)
    return display(increment * ((2 * steps.numerator + steps.denominator) // (2 * steps.denominator)))


def points_bounds(total, pending, maximum, rounding):
    if not maximum:
        return [None, None]
    return [normalized_grade(value, maximum, rounding) for value in (total, total + pending)]


def summarize_proposals(assessment, copy, awaiting):
    total = maximum = pending = Decimal(0)
    missing = []
    positive = set()
    exercises = {}
    mapping = assessment["structured_rubric"].get("question_exercises", {})
    rounding = decimal(assessment["rounding"])
    for item in assessment["rubric"]:
        key, limit = item["id"], decimal(item["max"])
        group = exercises.setdefault(mapping.get(item["question"], item["question"]), [Decimal(0), Decimal(0), False])
        if not item.get("bonus"):
            maximum += limit
        proposal = copy.get("proposals", {}).get(key, {})
        if key in awaiting or proposal.get("stale") or not proposal.get("status") or proposal.get("points") is None:
            missing.append(key)
            pending += limit
            group[1] += limit
            group[2] = True
            continue
        points = decimal(proposal["points"])
        total += points
        group[0] += points
        if points > 0:
            positive.add(key)
    conflicts = sorted({item["id"] for item in assessment["rubric"] if item["id"] in positive
                        and positive.intersection(item.get("incompatible", []))})
    bounds = points_bounds(total, pending, maximum, rounding) if not conflicts else [None, None]
    return {"total": display(total) if not conflicts else None, "maximum": display(maximum),
            "pending": display(pending), "missing": missing, "conflicts": conflicts,
            "bounds_on_20": bounds, "grade": bounds[0] if not missing and copy["complete"] else None,
            "exercises": {key: {"total": display(lower) if not incomplete and not conflicts else None,
                                "bounds_points": [display(lower), display(lower + unresolved)] if not conflicts else [None, None]}
                          for key, (lower, unresolved, incomplete) in exercises.items()}}


def score(assessment, copy):
    total = maximum = pending = Decimal(0)
    awaiting = blocked(assessment, copy)
    unresolved_references = reference_blocked(assessment)
    decisions = copy["decisions"]
    proposals = copy.get("proposals", {})
    states = {}
    missing = []
    positive = set()
    for item in assessment["rubric"]:
        key = item["id"]
        limit = decimal(item["max"])
        decision = decisions.get(key, {})
        status = decision.get("status")
        if status == "neutralise" and key not in unresolved_references:
            awaiting.discard(key)
            states[key] = "neutralise"
            continue
        if not item.get("bonus"):
            maximum += limit
        if key in awaiting or key in unresolved_references or status != "evalue" or decision.get("points") is None:
            pending += limit
            missing.append(key)
            proposal = proposals.get(key)
            if key in unresolved_references:
                states[key] = "en_attente_references"
            elif key in awaiting:
                states[key] = "en_attente_lecture"
            elif status == "a_revoir" or (proposal and not proposal.get("stale")):
                states[key] = "en_attente_arbitrage"
            else:
                states[key] = "non_evalue"
            continue
        states[key] = "evalue"
        points = decimal(decision["points"])
        total += points
        if points > 0:
            positive.add(key)
    conflicts = sorted({item["id"] for item in assessment["rubric"] if item["id"] in positive
                        and positive.intersection(item.get("incompatible", []))})
    grade = None
    if (maximum and not missing and not conflicts and copy["complete"] and copy["student_id"] is not None
            and copy["attendance"] == "present"):
        increment = decimal(assessment["rounding"])
        grade = (normalized_grade(total, maximum, increment) if assessment.get("structured_rubric") else
                 display((min(Decimal(20), 20 * total / maximum) / increment).quantize(1, ROUND_HALF_UP) * increment))
    result = {"total": display(total), "maximum": display(maximum), "pending": display(pending),
              "grade": grade, "missing": missing, "conflicts": conflicts, "blocked": sorted(awaiting),
              "criterion_states": states}
    if assessment.get("structured_rubric"):
        result["reference_blocked"] = sorted(unresolved_references)
        result["bounds_on_20"] = (points_bounds(total, pending, maximum, decimal(assessment["rounding"]))
                                  if not conflicts else [None, None])
        result["proposal_score"] = summarize_proposals(assessment, copy, awaiting | unresolved_references)
    return result
