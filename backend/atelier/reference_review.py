"""Confirm a structured rubric and the sources examined for its activation."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .grading import decimal, display
from .question_references import PageId, QuestionId
from .rubric_coherence import TOTAL_LINE, rubric_coherence
from .store import all_rows, load, one
from .structured_rubric import parse_structured_rubric


MAX_RUBRIC_BYTES = 512_000
DOCUMENT_LABELS = {"subject": "Sujet", "reference": "Corrigé", "rubric": "Barème détaillé lisible"}
GLOBAL = "__evaluation__"
ROW_IDENTIFIER = r"[\w.-]+"
QUESTION = re.compile(rf"^Question\s+({ROW_IDENTIFIER})\s*[):.]?\s*(.*)$", re.IGNORECASE)
EXERCISE = re.compile(rf"^Exercice\s+({ROW_IDENTIFIER})\s*[):.]?\s*(.*)$", re.IGNORECASE)
VARIANT = re.compile(r"^Variante\s*:\s*(.+)$", re.IGNORECASE)
RULE = re.compile(rf"^(Règle|Attendu|Consigne)\s+({ROW_IDENTIFIER})\s*:\s*(.+)$", re.IGNORECASE)
FileId = Annotated[int, Field(strict=True, ge=1)]


class DocumentRole(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: FileId
    role: Literal["subject", "reference", "rubric"]
    pages: list[PageId] = Field(default_factory=list, max_length=320)
    section: str = Field(default="", max_length=240)
    questions: list[QuestionId] = Field(default_factory=list, max_length=200)


class ReferenceArbitration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    resolution: Literal["confirmed", "blocked"]
    reason: str = Field(min_length=1, max_length=2000)
    file_id: FileId | None = None


class StructuredReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: FileId
    confirmed: bool = False
    document_roles: list[DocumentRole] = Field(default_factory=list, max_length=60)
    arbitrations: dict[QuestionId, ReferenceArbitration] = Field(default_factory=dict, max_length=201)
    allow_cross_question_evidence: bool = False
    activation_token: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def parse_local(raw):
    if len(raw) > MAX_RUBRIC_BYTES:
        raise HTTPException(413, "Le JSON de barème dépasse 512 000 octets.")
    try:
        return parse_structured_rubric(raw)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


def source_record(conn, identifier, source_id):
    return one(conn, """SELECT id, name, digest, byte_count, text_draft FROM source_file
        WHERE id=? AND assessment_id=? AND kind='rubric_json'""", (source_id, identifier,))


def source_preview(conn, blobs, identifier, source_id):
    document = source_record(conn, identifier, source_id)
    try:
        with (blobs / document["digest"]).open("rb") as stream:
            raw = stream.read(MAX_RUBRIC_BYTES + 1)
    except OSError:
        raise HTTPException(409, "L’original est indisponible. Vérifiez la sauvegarde des sources.") from None
    if len(raw) != document["byte_count"] or hashlib.sha256(raw).hexdigest() != document["digest"]:
        raise HTTPException(409, "L’empreinte de l’original ne correspond plus au barème importé.")
    result = load(document["text_draft"])
    # Le libellé est comparé aux noms déjà enregistrés, sans opération sur un chemin fourni.
    documents = all_rows(conn, """SELECT id, kind, name, digest FROM source_file
        WHERE assessment_id=? AND kind IN ('subject','reference','rubric') ORDER BY id""", (identifier,))
    matches = [item for item in documents if item["name"].casefold() == result["source"].casefold()]
    return {**result, "source_id": source_id, "name": document["name"], "digest": document["digest"],
            "source_matches": matches}


def document_texts(doc, roles, labels):
    text = doc["text_draft"] or ""
    if roles.pages and len(labels) > 1:
        if "\f" not in text:
            return []
        pieces = text.split("\f")
        return [(f"page {labels[page]}", pieces[labels[page] - 1])
                for page in roles.pages if labels[page] <= len(pieces)]
    if "\f" in text:
        return [(f"page {index}", value) for index, value in enumerate(text.split("\f"), 1)]
    if text:
        return [("page 1" if len(labels) == 1 else "texte extrait", text)]
    return []


def section_lines(text, section):
    lines = [(line, value.strip()) for line, value in enumerate(text.splitlines(), 1) if value.strip()]
    if not section:
        return lines
    first = next((index for index, (_, value) in enumerate(lines) if value.casefold() == section.casefold()), None)
    if first is None:
        return []
    last = next((index for index in range(first + 1, len(lines))
                 if QUESTION.fullmatch(lines[index][1]) or EXERCISE.fullmatch(lines[index][1])), len(lines))
    return lines[first:last]


def finding(code, question, source, localization, message, *, file_id=None, blocking=True):
    return {"code": code, "question": question, "source": source, "localization": localization,
            "message": message, "file_id": file_id, "blocking": blocking}


def check_document(doc, role, labels, assessment, preview):
    questions = {item["id"]: item for item in preview["questions"]}
    exercises = {item["id"]: Decimal(0) for item in preview["exercises"]}
    references = assessment.get("question_references", {})
    criteria = {item["id"]: item for item in assessment["rubric"]}
    maxima = defaultdict(Decimal)
    for item in criteria.values():
        if not item["bonus"]:
            maxima[item["question"]] += decimal(item["max"])
            exercises[questions[item["question"]]["exercise"]] += decimal(item["max"])
    source = f"{DOCUMENT_LABELS[role.role]} · {doc['name']}"
    scope = role.section or "document"
    payloads = [(location, lines) for location, text in document_texts(doc, role, labels)
                if (lines := section_lines(text, role.section.strip()))]
    if not payloads:
        yield finding("document_unreadable", None, source, scope,
                      "Le texte de ce périmètre reste à contrôler sur l’original.", file_id=doc["id"], blocking=False)
        return
    question, exercise, detected = None, None, set()
    for location, lines in payloads:
        for number, line in lines:
            position = f"{location}, ligne {number}"
            if match := QUESTION.fullmatch(line):
                question = match[1].rstrip(".")
                detected.add(question)
                if question not in questions:
                    yield finding("unknown_document_question", None, source, position,
                                  f"La question {question} est absente du JSON.", file_id=doc["id"])
                elif (role.role == "subject" and match[2] and (text := references.get(question, {}).get("statement"))
                      and normalize(text.splitlines()[0]) != normalize(match[2])):
                    yield finding("statement_difference", question, source, position,
                                  f"L’énoncé enregistré diffère du libellé extrait « {match[2][:200]} ».", file_id=doc["id"])
            elif match := EXERCISE.fullmatch(line):
                question, exercise = None, match[1].rstrip(".")
                if exercise not in exercises:
                    yield finding("unknown_document_exercise", None, source, position,
                                  f"L’exercice {exercise} est absent du JSON.", file_id=doc["id"])
            elif match := TOTAL_LINE.fullmatch(line):
                label = match["label"].casefold()
                general = label in {"total général", "total du sujet", "total du corrigé"}
                expected = (sum(maxima.values()) if general or (question is None and exercise is None)
                            else maxima.get(question) if question else exercises.get(exercise))
                if expected is not None and decimal(match["points"]) != expected:
                    yield finding("document_total", None if general else question, source, position,
                                  f"{match['points']} point(s) annoncé(s) pour {display(expected.normalize())} au barème préparé.",
                                  file_id=doc["id"])
            elif (match := VARIANT.fullmatch(line)) and normalize(match[1]) != normalize(assessment["variant"]):
                yield finding("document_variant", question, source, position,
                              f"Variante « {match[1][:120]} » dans le document, « {assessment['variant']} » pour l’évaluation.",
                              file_id=doc["id"])
            elif match := RULE.fullmatch(line):
                term, key, value = match.groups()
                item = criteria.get(key)
                expected = (references.get(key, {}).get("instructions") if term.casefold() == "consigne"
                            else item["rules"] if item else None)
                if not expected or normalize(value) not in normalize(expected):
                    yield finding("document_rule", item["question"] if item else key if key in questions else question,
                                  source, position, f"{term} {key} à rapprocher du barème préparé « {value[:200]} ».", file_id=doc["id"])
    if role.role in {"subject", "reference"}:
        expected = set(role.questions or questions)
        if undetected := expected - detected:
            yield finding("document_coverage", None, source, scope,
                          "Questions sans en-tête reconnu dans ce périmètre, à rapprocher de l’original : "
                          + ", ".join(key for key in questions if key in undetected), file_id=doc["id"], blocking=False)


def normalize(text):
    return " ".join(text.casefold().split())


def prepare_review(conn, assessment, preview, review):
    available = all_rows(conn, """SELECT id, kind, name, digest, text_draft FROM source_file
        WHERE assessment_id=? AND kind IN ('subject','reference','rubric') ORDER BY id""", (assessment["id"],))
    documents = {item["id"]: item for item in available}
    question_exercises = {item["id"]: item["exercise"] for item in preview["questions"]}
    exercises = {item["id"] for item in preview["exercises"]}
    for question, reference in assessment.get("question_references", {}).items():
        if reference["exercise"] not in exercises:
            raise HTTPException(422, f"Rattachez {question} à un exercice déclaré dans le JSON.")
        question_exercises[question] = reference["exercise"]
    declared = [item["id"] for item in preview["criteria"]]
    if [item["id"] for item in assessment["rubric"]] != declared:
        raise HTTPException(422, "Conservez les identifiants et l’ordre des critères importés. Déposez un nouvel original pour modifier leur liste.")
    for item in assessment["rubric"]:
        if item["question"] not in question_exercises:
            raise HTTPException(422, f"La question du critère {item['id']} est absente du JSON.")
        if not item["values"]:
            raise HTTPException(422, f"Indiquez explicitement les crédits autorisés du critère {item['id']}.")
    if review.arbitrations.keys() - (question_exercises.keys() | {GLOBAL}):
        raise HTTPException(422, "Un arbitrage vise une question absente du JSON.")
    roles, findings, selected = [], [], set()
    counts = Counter(item.file_id for item in review.document_roles)
    whole = Counter(item.file_id for item in review.document_roles if not item.pages and not item.section.strip())
    for item in review.document_roles:
        doc = documents.get(item.file_id)
        if not doc:
            raise HTTPException(422, "Associez un document pédagogique importé dans cette évaluation.")
        labels = {row["id"]: row["number"] for row in all_rows(conn, """SELECT id,number FROM source_page
            WHERE file_id=? ORDER BY number""", (item.file_id,))}
        if set(item.pages) - labels.keys() or len(set(item.pages)) != len(item.pages):
            raise HTTPException(422, "Une page de rôle est absente de ce fichier ou apparaît deux fois.")
        if set(item.questions) - question_exercises.keys() or len(set(item.questions)) != len(item.questions):
            raise HTTPException(422, "Les questions d’un rôle doivent appartenir à ce barème et figurer une seule fois.")
        if counts[item.file_id] > 1 and whole[item.file_id] > 1:
            raise HTTPException(422, "Localisez les rôles du document combiné par des pages ou des sections.")
        anchor = (item.file_id, item.role, tuple(sorted(item.pages)), item.section.strip(), tuple(sorted(item.questions)))
        if anchor in selected:
            raise HTTPException(422, "Le même périmètre est associé deux fois à ce rôle.")
        selected.add(anchor)
        roles.append({**item.model_dump(), "section": item.section.strip(), "name": doc["name"], "digest": doc["digest"]})
        for alert in check_document(doc, item, labels, assessment, preview):
            if not item.questions or alert["question"] in item.questions:
                findings.append(alert)
            elif alert["question"] is None:
                findings.extend({**alert, "question": question} for question in item.questions)
    for question, reference in assessment.get("question_references", {}).items():
        if not reference["figure_ids"]:
            continue
        allowed = {page for item in roles if item["role"] in {"subject", "reference"}
                   and (not item["questions"] or question in item["questions"])
                   for page in (item["pages"] or [row[0] for row in conn.execute(
                       "SELECT id FROM source_page WHERE file_id=?", (item["file_id"],))])}
        if set(reference["figure_ids"]) - allowed:
            raise HTTPException(422, f"Associez la figure de {question} à un rôle de sujet ou de corrigé dans le périmètre relu.")
    selected_ids = {role["file_id"] for role in roles}
    if any(item.file_id is not None and item.file_id not in selected_ids for item in review.arbitrations.values()):
        raise HTTPException(422, "L’arbitrage doit citer un document associé à un rôle de cette évaluation.")
    for role in sorted(DOCUMENT_LABELS.keys() - {item["role"] for item in roles}):
        message = ("Vue de barème lisible dérivée du JSON disponible." if role == "rubric"
                   else "Aucun document n’est associé à ce rôle. Confirmez seulement les questions pour lesquelles vous disposez de ce texte.")
        findings.append(finding("role_missing", None, DOCUMENT_LABELS[role], "évaluation", message, blocking=False))
    if preview["source"] and not ({row["id"] for row in preview["source_matches"]} & selected_ids):
        findings.append(finding("source_unmatched", None, "Barème JSON", "$.source",
                                f"Pièce citée à rapprocher avec un document local : {preview['source']}.", blocking=False))
    for warning in rubric_coherence(assessment):
        if warning["code"] in {"announced_total", "source_totals", "numeric_reference"}:
            findings.append(finding(warning["code"], warning.get("question"), warning["source"],
                                    f"ligne {warning['source_line']}" if "source_line" in warning else "texte relu",
                                    warning["message"]))
    arbitrations = {key: item.model_dump(exclude_none=True) for key, item in review.arbitrations.items()}
    blocked = {key for key, decision in arbitrations.items() if key != GLOBAL and decision["resolution"] == "blocked"}
    for row in findings:
        if row["blocking"]:
            for key in [row["question"]] if row["question"] in question_exercises else question_exercises:
                decision = arbitrations.get(key, arbitrations.get(GLOBAL) if row["question"] is None else None)
                if not decision or decision["resolution"] != "confirmed":
                    blocked.add(key)
    if arbitrations.get(GLOBAL, {}).get("resolution") == "blocked":
        blocked.update(key for key in question_exercises if arbitrations.get(key, {}).get("resolution") != "confirmed")
    references = assessment.get("question_references", {})
    blocked.update(key for key in question_exercises if not references.get(key, {}).get("statement", "").strip()
                   or not references.get(key, {}).get("reference", "").strip())
    return {"source_id": preview["source_id"], "name": preview["name"], "title": preview["title"],
            "digest": preview["digest"], "format_version": preview["format_version"], "declared_version": preview["declared_version"],
            "source": preview["source"], "unit": preview["unit"], "question_exercises": question_exercises,
            "rules": preview["rules"], "data": preview["data"], "document_roles": roles, "arbitrations": arbitrations,
            "confirmed": review.confirmed, "blocked_questions": [key for key in question_exercises if key in blocked],
            "document_findings": findings, "allow_cross_question_evidence": review.allow_cross_question_evidence}


def review_token(assessment, effect):
    return hashlib.sha256(json.dumps([assessment, effect], sort_keys=True, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()
