"""Correct a PAP association while keeping past applications and retiring the old access path."""

import hashlib
import hmac
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator

from . import pap
from .copies import accommodation_changes, get_copy, invalidate, persist
from .grading import dependent
from .store import all_rows, dump, load, now, one, require_version


class Reassignment(pap.RestrictedModel):
    version: int = Field(ge=1)
    target_student_id: int | None = Field(default=None, ge=1)
    reason: str = Field(min_length=1, max_length=1000)
    identity_confirmed: bool = False

    @model_validator(mode="after")
    def student_confirmation(self):
        if (self.target_student_id is not None) != self.identity_confirmed:
            raise ValueError("Confirmez l’identité visée ou choisissez la dissociation en attente d’identification.")
        return self


class ReassignmentConfirmation(Reassignment):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


def histories(conn, student_id, reference):
    return all_rows(conn, """SELECT a.id,a.assessment_id,a.version,a.data,
        a.version=(SELECT max(other.version) FROM pap_application other
                   WHERE other.assessment_id=a.assessment_id AND other.student_id=a.student_id) AS active
        FROM pap_application a WHERE a.student_id=? AND EXISTS (
            SELECT 1 FROM json_each(a.data,'$.items') AS entry WHERE json_extract(entry.value,'$.source')=?
        ) ORDER BY a.assessment_id,a.version""", (student_id, reference))


def adjust_application(conn, workspace_id, source, row):
    student_id = source["student_id"]
    assessment = pap.scope(conn, workspace_id, row["assessment_id"], student_id)
    previous = load(row["data"])
    removed = [item for item in previous["items"] if item["source"] == source["id"]]
    retained = [item for item in previous["items"] if item["source"] != source["id"]]
    spelling = {item["criterion_id"] for item in retained if item["category"] == "spelling" and item["actual"] == "applied"}
    rules = [rule for rule in previous["rules"] if rule["criterion_id"] in spelling]
    affected = dependent(assessment, accommodation_changes(previous["rules"], rules))
    base = previous.get("base")
    remaining = {item["question"] for item in retained if item["category"] == "withdrawn_question" and item["actual"] == "applied"}
    variant_review = previous.get("variant_review", False) or bool(base and set(base["questions"]) - remaining)
    if variant_review and base:
        base = {**base, "questions": [question for question in base["questions"] if question in remaining]} if remaining else None
    result = {**previous, "status": "needs_reassessment", "items": retained, "rules": rules, "base": base,
              "variant_review": variant_review, "removed_categories": sorted({item["category"] for item in removed}),
              "assessment_version": assessment["version"]}
    copies = []
    for row_copy in all_rows(conn, "SELECT id FROM submission WHERE assessment_id=? AND student_id=? ORDER BY id",
                             (row["assessment_id"], student_id)):
        copy = get_copy(conn, row_copy["id"])
        copies.append({"id": copy["id"], "version": copy["version"],
                       "decisions_to_review": sorted(affected & copy["decisions"].keys()),
                       "annotations_to_review": [item["id"] for item in copy["annotations"]
                                                 if item.get("criterion_id") in affected],
                       "feedback_to_review": bool(copy["feedback"] and (affected or variant_review)),
                       "snapshot_obsolete": bool(copy["final_id"] and (affected or variant_review))})
    return result, {"assessment_id": row["assessment_id"], "application_version": row["version"],
                    "affected_criteria": sorted(affected), "variant_review": variant_review, "copies": copies,
                    "removed_categories": result["removed_categories"]}


def preview(conn, workspace_id, reference, payload):
    source = pap.source_by_reference(conn, workspace_id, reference)
    require_version(source, payload.version)
    past_id = source["student_id"]
    if past_id is None or past_id == payload.target_student_id:
        raise HTTPException(422, "Choisissez une autre association ou laissez la pièce en attente d’identification.")
    if payload.target_student_id is not None:
        pap.student_in_workspace(conn, workspace_id, payload.target_student_id)
    past = histories(conn, past_id, reference)
    if not past:
        raise HTTPException(409, "Utilisez la revue de la source avant toute application historique.")
    active = [adjust_application(conn, workspace_id, source, row) for row in past if row["active"]]
    successors = all_rows(conn, "SELECT id,version FROM pap_document WHERE replaces_id=? ORDER BY id", (source["internal_id"],))
    measure_head = all_rows(conn, """SELECT reference,max(version) AS version FROM pap_measure
                                     WHERE document_id=? GROUP BY reference ORDER BY reference""", (source["internal_id"],))
    digest_basis = [workspace_id, reference, past_id, payload.model_dump(exclude={"token"}),
                    [(row["id"], row["version"]) for row in past], active, successors, measure_head]
    token = hashlib.sha256(dump(digest_basis).encode()).hexdigest()
    public = {"token": token, "applications": [impact for _, impact in active], "historical_applications": len(past),
              "isolated_successors": len(successors), "measures_to_review": len(measure_head)}
    return source, active, public


def confirm(conn, workspace_id, reference, payload, author):
    source, active, impact = preview(conn, workspace_id, reference, payload)
    if not hmac.compare_digest(impact["token"], payload.token):
        raise HTTPException(409, "Le dossier a changé. Préparez un nouvel aperçu de dissociation.")
    stamp = now()
    successor = uuid4().hex
    receipt = one(conn, """INSERT INTO pap_dissociation(document_id,previous_student_id,previous_reference,
        successor_reference,previous_version,digest,reason,author,created_at) VALUES(?,?,?,?,?,?,?,?,?) RETURNING id""",
        (source["internal_id"], source["student_id"], reference, successor, source["version"],
         source["digest"], payload.reason, author, stamp))
    conn.execute("UPDATE mutation_receipt SET result_id=NULL WHERE result_kind='pap_document' AND result_id=?",
                 (source["internal_id"],))
    conn.execute("""UPDATE pap_document SET replaces_id=NULL,version=version+1
                    WHERE replaces_id=?""", (source["internal_id"],))
    conn.execute("""UPDATE pap_document SET student_id=?,candidate_id=?,reference=?,reading_confirmed=0,replaces_id=NULL,
        author=?,reviewed_at=?,version=version+1 WHERE id=?""",
        (payload.target_student_id, payload.target_student_id, successor, author, stamp, source["internal_id"]))
    pap.reopen_measures(conn, source, author)
    for application, entry in active:
        assessment_id = entry["assessment_id"]
        student_id = source["student_id"]
        conn.execute("""INSERT INTO pap_application(assessment_id,student_id,version,data,author,created_at)
                        VALUES(?,?,?,?,?,?)""",
                     (assessment_id, student_id, entry["application_version"] + 1, dump(application), author, stamp))
        conn.execute("UPDATE roster SET condition_version=condition_version+1 WHERE assessment_id=? AND student_id=?",
                     (assessment_id, student_id))
        if not (entry["affected_criteria"] or entry["variant_review"]):
            continue
        for item in entry["copies"]:
            copy = get_copy(conn, item["id"])
            invalidate(copy, entry["affected_criteria"])
            if item["feedback_to_review"]:
                copy["feedback_needs_review"] = True
            persist(conn, copy, "réexamen après dissociation d’une source", author=author)
    return receipt["id"]


def current_receipt(conn, workspace_id, identifier):
    saved = one(conn, "SELECT * FROM pap_dissociation WHERE id=?", (identifier,))
    result = conn.execute(f"SELECT {pap.SOURCE_COLUMNS} FROM pap_document WHERE workspace_id=? AND reference=?",
                          (workspace_id, saved["successor_reference"])).fetchone()
    if result is None:
        raise HTTPException(410, "La pièce issue de cette dissociation a depuis changé.")
    return {"document": pap.public_source(conn, dict(result)), "previous_document": saved["previous_reference"],
            "confirmed_at": saved["created_at"]}


def application_history(conn, workspace_id, assessment_id, student_id):
    pap.scope(conn, workspace_id, assessment_id, student_id)
    versions = all_rows(conn, """SELECT version,data,author,created_at FROM pap_application
                                 WHERE assessment_id=? AND student_id=? ORDER BY version DESC""",
                        (assessment_id, student_id))
    receipts = all_rows(conn, """SELECT previous_reference AS previous_document,previous_version AS version,
        digest,reason,author,created_at FROM pap_dissociation
        WHERE previous_student_id=? ORDER BY id DESC""", (student_id,))
    used = {item["source"] for row in versions for item in load(row["data"])["items"]}
    return {"applications": [{**{key: value for key, value in row.items() if key != "data"},
                              "application": load(row["data"])} for row in versions],
            "dissociations": [row for row in receipts if row["previous_document"] in used]}
