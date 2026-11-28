from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
import hashlib
import json
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .feedback import draft_warnings, matches_local_draft, review_warnings
from .grading import (Annotation, DecisionInput, Mask, Region, anchored_criteria, assembled_proof, blocked,
                      check_points, corroborate, criterion, decimal, dependent, linked_evidence, reference_blocked,
                      region_criteria, same_question_evidence, score, validate_region_links, validated_code,
                      written_evidence_matches)
from .pap import latest_application
from .reading_policy import accepted_marks
from .school import ATTENDANCE
from .store import all_rows, audit, dump, load, now, one, require_version

PAGE_SQL = """SELECT p.*,f.name,f.assessment_id,f.kind,f.digest AS original_digest,
              a.copy_id,a.position,a.role,a.printed_number,a.note,
              EXISTS (SELECT 1 FROM source_page p2 JOIN source_file f2 ON f2.id=p2.file_id
                  WHERE p2.digest=p.digest AND p2.id<>p.id AND f2.assessment_id=f.assessment_id
                  AND f2.kind=f.kind) AS duplicate FROM source_page p JOIN source_file f ON p.file_id=f.id
              LEFT JOIN assignment a ON p.id=a.page_id"""


class PaginationGap(BaseModel):
    kind: Literal["missing_page", "missing_back"]
    label: str = Field(min_length=1, max_length=250)
    questions: list[str] = Field(default_factory=list, max_length=80)


class OralEvidenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    observed_on: date
    response: str = Field(min_length=1, max_length=4000)
    confirmed: Literal[True]


class CopyInput(BaseModel):
    student_id: int | None = None
    page_ids: list[int] = Field(default_factory=list, max_length=100)
    complete: bool = False
    pagination_gaps: list[PaginationGap] = Field(default_factory=list, max_length=30)
    duplicate_reason: str = Field(default="", max_length=1000)
    attendance: str = "present"
    attempt: int = Field(default=1, ge=1, le=30)


class CopyPatch(BaseModel):
    version: int = Field(ge=1)
    student_id: int | None = None
    page_ids: list[int] | None = Field(default=None, max_length=100)
    complete: bool | None = None
    pagination_gaps: list[PaginationGap] | None = Field(default=None, max_length=30)
    duplicate_reason: str = Field(default="", max_length=1000)
    attendance: str | None = None
    regions: list[Region] | None = Field(default=None, max_length=500)
    annotations: list[Annotation] | None = Field(default=None, max_length=300)
    masks: list[Mask] | None = Field(default=None, max_length=100)
    feedback: str | None = Field(default=None, max_length=12_000)
    feedback_source: Literal["local", "human"] = "human"
    copy_summary: str | None = Field(default=None, max_length=1000)


def get_assessment(conn, identifier):
    value = one(conn, "SELECT * FROM assessment WHERE id=?", (identifier,))
    value["rubric"] = load(value["rubric"])
    value["curriculum"] = load(value["curriculum"]) if value["curriculum"] else None
    revision = conn.execute("""SELECT json_extract(data,'$.question_references'), json_extract(data,'$.session'),
               json_extract(data,'$.expected_maximum'), json_extract(data,'$.structured_rubric'),
               json_extract(data,'$.reference_sources')
        FROM assessment_revision WHERE assessment_id=? AND version=?""", (identifier, value["version"])).fetchone()
    if revision:
        if revision[0]:
            value["question_references"] = load(revision[0])
        if revision[1]:
            value["session"] = revision[1]
        if revision[2] is not None:
            value["expected_maximum"] = revision[2]
        if revision[3]:
            value["structured_rubric"] = load(revision[3])
            value["reference_sources"] = load(revision[4])
            return value
    value["reference_sources"] = all_rows(conn, """SELECT id,kind,digest FROM source_file
        WHERE assessment_id=? AND kind IN ('subject','reference','rubric') ORDER BY id""", (identifier,))
    return value


def get_copy(conn, identifier):
    row = one(conn, "SELECT * FROM submission WHERE id=?", (identifier,))
    data = load(row.pop("data"))
    data.setdefault("pagination_gaps", [])
    data.setdefault("feedback_needs_review", False)
    data.setdefault("rescan_requests", [])
    return {**row, **data}


def student_for(conn, assessment_id, student_id):
    if student_id is None:
        return None
    result = one(conn, "SELECT identity FROM roster WHERE assessment_id=? AND student_id=?",
                 (assessment_id, student_id), "Cet élève ne figure pas dans la liste figée de cette évaluation.")
    return load(result["identity"])


def conditions_for(conn, assessment_id, student_id, *, include_pap=True):
    if student_id is None:
        return {"version": 1, "expected_variant": None, "accommodations": []}
    row = one(conn, """SELECT condition_version AS version,expected_variant,accommodations
              FROM roster WHERE assessment_id=? AND student_id=?""", (assessment_id, student_id),
              "Cet élève ne figure pas dans la liste figée de cette évaluation.")
    row["accommodations"] = load(row["accommodations"])
    if include_pap:
        application = latest_application(conn, assessment_id, student_id)
        if application["version"]:
            row["pap_application_version"] = application["version"]
        if application.get("variant_review"):
            row["variant_review"] = True
        if application["rules"]:
            rubric = load(one(conn, "SELECT rubric FROM assessment WHERE id=?", (assessment_id,))["rubric"])
            eligible = {item["id"] for item in rubric if item.get("pap_spelling")}
            row["accommodations"].extend(rule for rule in application["rules"] if rule["criterion_id"] in eligible)
    return row


def update_roster_attendance(conn, assessment_id, student_id, attendance):
    conn.execute("""UPDATE roster SET attendance=?,condition_version=condition_version+1
                   WHERE assessment_id=? AND student_id=? AND attendance<>?""",
                 (attendance, assessment_id, student_id, attendance))


def check_attribution(assessment, conditions):
    expected = conditions["expected_variant"]
    if expected is not None and expected != assessment["variant"]:
        raise HTTPException(409, f"La liste attend la variante {expected}, alors que cette évaluation utilise la variante {assessment['variant']}.")


def accommodation_changes(before, after):
    previous = {item["criterion_id"]: item["instruction"] for item in before}
    current = {item["criterion_id"]: item["instruction"] for item in after}
    return {key for key in previous.keys() | current.keys() if previous.get(key) != current.get(key)}


def verify_pagination(assessment, gaps):
    questions = {item["question"] for item in assessment["rubric"]}
    for gap in gaps:
        if not gap["label"].strip() or any(question not in questions for question in gap["questions"]):
            raise HTTPException(422, "Précisez le feuillet attendu et utilisez les questions du barème.")


def pagination_warnings(pages):
    numbers = Counter(page["printed_number"] for page in pages
                      if page["role"] in ("answer", "continuation") and page["printed_number"] is not None)
    warnings = [f"Numéro relevé plusieurs fois : {number}." for number, count in sorted(numbers.items()) if count > 1]
    if len(numbers) > 1:
        missing = [str(value) for value in range(min(numbers), max(numbers) + 1) if value not in numbers]
        if missing:
            warnings.append("Numéro non rencontré sur les pages présentes : " + ", ".join(missing) + ".")
    return warnings


def page_records(conn, copy_id):
    return all_rows(conn, PAGE_SQL + " WHERE a.copy_id=? ORDER BY a.position", (copy_id,))


def page_record(conn, page_id):
    return one(conn, PAGE_SQL + " WHERE p.id=?", (page_id,))


def current(conn, identifier, history=True):
    copy = get_copy(conn, identifier)
    if copy.get("reading_acceptances"):
        copy["reading_acceptances"] = accepted_marks(copy)
    assessment = get_assessment(conn, copy["assessment_id"])
    student = student_for(conn, assessment["id"], copy["student_id"])
    pages = page_records(conn, identifier)
    copy["page_ids"] = [page["id"] for page in pages]
    copy["pagination_warnings"] = pagination_warnings(pages)
    if assessment.get("structured_rubric"):
        copy["blank_page_ids"] = [page["id"] for page in pages if page["role"] == "blank"]
        provenance = {page["id"]: assembled_proof(page) for page in pages}
        for proposal in copy["proposals"].values():
            if (proof := proposal.get("proof_page")) and provenance.get(proof["page_id"]) != proof:
                proposal["stale"] = True
        if history:
            copy["additional_evidence"] = additional_evidence(assessment, copy)
    conditions = conditions_for(conn, assessment["id"], copy["student_id"])
    copy["accommodations"] = conditions["accommodations"]
    copy["expected_variant"] = conditions["expected_variant"]
    copy["score"] = score(assessment, copy)
    if conditions.get("variant_review"):
        copy["variant_needs_review"] = True
        copy["score"]["grade"] = None
    copy["feedback_warnings"] = review_warnings(copy["feedback"])
    if copy.get("copy_summary"):
        copy["summary_warnings"] = draft_warnings(copy["copy_summary"])
    copy["finalized"] = copy["final_id"] is not None
    copy["pedagogical_state"] = (
        "validée" if copy["finalized"] else "à revalider" if conn.execute(
            "SELECT 1 FROM snapshot WHERE copy_id=? LIMIT 1", (identifier,)).fetchone()
        else "attribution à vérifier" if not student else "pages à vérifier" if copy["pagination_gaps"]
        else "lecture à revoir" if copy["score"]["blocked"]
        else "correction proposée" if copy["proposals"] else "prête à corriger" if copy["regions"] or copy.get("oral_evidence") else "importée"
    )
    result = {"copy": copy, "assessment": assessment, "student": student, "pages": pages}
    if history:
        result["history"] = all_rows(conn, """SELECT version,date,kind,json_extract(data,'$.review_reason') AS reason
            FROM copy_revision WHERE copy_id=? ORDER BY version DESC""", (identifier,))
        result["snapshots"] = all_rows(conn, "SELECT id,created_at FROM snapshot WHERE copy_id=? ORDER BY id DESC",
                                       (identifier,))
    return result


def current_copy_work(copy):
    if copy["finalized"]:
        return "exports_ready"
    if copy["attendance"] != "present":
        return "outside_correction"
    if copy["student_id"] is None:
        return "assignment_pending"
    if copy.get("variant_needs_review"):
        return "conditions_pending"
    if copy["score"]["blocked"] or any(not region["validated"] or region.get("contradiction") for region in copy["regions"]):
        return "reading_pending"
    if not copy["regions"] and not copy.get("oral_evidence"):
        return "reading_pending"
    if not copy["complete"]:
        return "assembly_pending"
    if copy["score"]["grade"] is None:
        return "correction_pending"
    return "return_pending"


def check_new_duplicates(conn, assessment_id, current_ids, wanted_ids, reason):
    new_ids = set(wanted_ids) - set(current_ids)
    if not new_ids:
        return []
    rows = all_rows(conn, """SELECT p.id,p.digest,a.copy_id FROM source_page p
           JOIN source_file f ON p.file_id=f.id LEFT JOIN assignment a ON a.page_id=p.id
           WHERE f.assessment_id=? AND f.kind='scan'""", (assessment_id,))
    digests = defaultdict(list)
    current_ids, wanted_ids = set(current_ids), set(wanted_ids)
    for row in rows:
        if row["id"] in wanted_ids or (row["copy_id"] is not None and row["id"] not in current_ids):
            digests[row["digest"]].append(row["id"])
    duplicates = sorted(page for ids in digests.values() if len(ids) > 1 and new_ids.intersection(ids) for page in ids)
    if duplicates and not reason.strip():
        raise HTTPException(409, {"message": "Des images identiques sont présentes. Vérifiez les pages puis expliquez la conservation du doublon.",
                                  "duplicate_page_ids": duplicates})
    return duplicates


def insert_placements(conn, copy_id, pages):
    conn.executemany(
        "INSERT INTO assignment(page_id,copy_id,position,role,printed_number,note) VALUES (?,?,?,?,?,?)",
        [(page["id"], copy_id, position, page.get("role") or "answer", page.get("printed_number"), page.get("note") or "")
         for position, page in enumerate(pages)],
    )


def placements_for(conn, assessment_id, copy_id, previous, pages, duplicate_reason):
    if len(set(pages)) != len(pages):
        raise HTTPException(422, "Une même page est sélectionnée deux fois.")
    wanted = []
    for page_id in pages:
        page = page_record(conn, page_id)
        if page["assessment_id"] != assessment_id or page["kind"] != "scan" or page["copy_id"] not in (None, copy_id):
            raise HTTPException(409, f"La page {page_id} ne peut pas être assemblée dans cette copie.")
        wanted.append(page)
    duplicates = check_new_duplicates(conn, assessment_id, previous, pages, duplicate_reason)
    return wanted, duplicates


def set_pages(conn, assessment_id, copy_id, pages, duplicate_reason=""):
    previous = [page["id"] for page in page_records(conn, copy_id)]
    wanted, duplicates = placements_for(conn, assessment_id, copy_id, previous, pages, duplicate_reason)
    write_placements(conn, copy_id, wanted, duplicates, duplicate_reason)


def write_placements(conn, copy_id, wanted, duplicates, duplicate_reason):
    if duplicates:
        audit(conn, "conservation de doublon", copy_id, {"pages": duplicates, "reason": duplicate_reason.strip()})
    conn.execute("DELETE FROM assignment WHERE copy_id=?", (copy_id,))
    insert_placements(conn, copy_id, wanted)


def state_fields(copy):
    fields = {key: copy[key] for key in ("complete", "attendance", "regions", "decisions", "proposals",
                                       "annotations", "masks", "feedback", "feedback_needs_review", "pagination_gaps",
                                       "rescan_requests")}
    for key in ("copy_summary", "summary_needs_review", "feedback_origin", "summary_origin", "annotation_origins"):
        if key in copy:
            fields[key] = copy[key]
    if copy.get("oral_evidence"):
        fields["oral_evidence"] = copy["oral_evidence"]
    if copy.get("reading_acceptances"):
        accepted = accepted_marks(copy)
        if accepted:
            fields["reading_acceptances"] = accepted
    return fields


def revision(conn, copy, kind, *, reason=None):
    history = {**state_fields(copy), "student_id": copy["student_id"], "pages": page_records(conn, copy["id"]),
               "final_id": copy["final_id"], "assessment_id": copy["assessment_id"],
               "conditions": conditions_for(conn, copy["assessment_id"], copy["student_id"])}
    if reason:
        history["review_reason"] = reason
    conn.execute("INSERT INTO copy_revision VALUES (?,?,?,?,?)",
                 (copy["id"], copy["version"], now(), kind, dump(history)))


def needs_written_pages(assessment):
    return not assessment["rubric"] or any(item.get("evidence_mode") != "oral" for item in assessment["rubric"])


def create_copy(conn, assessment_id, payload):
    assessment = get_assessment(conn, assessment_id)
    check_attribution(assessment, conditions_for(conn, assessment_id, payload.student_id))
    gaps = [entry.model_dump() for entry in payload.pagination_gaps]
    verify_pagination(assessment, gaps)
    if payload.attendance not in ATTENDANCE or (payload.complete and (gaps or not payload.page_ids and needs_written_pages(assessment))):
        raise HTTPException(422, "Complétude ou état de présence incohérent.")
    data = {"complete": payload.complete, "attendance": payload.attendance, "regions": [], "decisions": {},
            "proposals": {}, "annotations": [], "masks": [], "feedback": "", "feedback_needs_review": False,
            "pagination_gaps": gaps, "rescan_requests": []}
    copy = one(conn, """INSERT INTO submission(assessment_id,student_id,attempt,data)
        VALUES (?,?,?,?) RETURNING *""", (assessment_id, payload.student_id, payload.attempt, dump(data)))
    set_pages(conn, assessment_id, copy["id"], payload.page_ids, payload.duplicate_reason)
    if payload.student_id is not None:
        update_roster_attendance(conn, assessment_id, payload.student_id, payload.attendance)
    revision(conn, {**copy, **data}, "assemblage")
    return current(conn, copy["id"], history=False)["copy"]


def invalidate(copy, keys):
    keys = set(keys)
    if keys and copy["feedback"]:
        copy["feedback_needs_review"] = True
    if keys and copy.get("copy_summary"):
        copy["summary_needs_review"] = True
    for key in keys:
        if key in copy["decisions"]:
            copy["decisions"][key]["status"] = "a_revoir"
        if key in copy["proposals"]:
            copy["proposals"][key]["stale"] = True
    for annotation in copy["annotations"]:
        if annotation.get("criterion_id") in keys:
            annotation["needs_review"] = True


def persist(conn, copy, kind, invalidate_snapshot=True, *, author=None, reason=None):
    copy["version"] += 1
    if invalidate_snapshot:
        copy["final_id"] = None
    conn.execute("UPDATE submission SET data=?,version=?,student_id=?,final_id=? WHERE id=?",
                 (dump(state_fields(copy)), copy["version"], copy["student_id"], copy["final_id"], copy["id"]))
    revision(conn, copy, kind, reason=reason)
    trace = {"version": copy["version"]}
    if author is not None:
        trace["author"] = author
    audit(conn, kind, copy["id"], trace)


def remove_orphaned_continuations(regions):
    ids = {region["id"] for region in regions}
    return [{**region, **{link: None for link in ("continuation", "arrow_to")
                         if region.get(link) and region[link] not in ids}}
            for region in regions]


def changed_region_ids(before, after):
    presentation_fields = {"presentation", "presentation_disputed"}
    old = {region["id"]: Region.model_validate(region).model_dump(exclude=presentation_fields) for region in before}
    new = {region["id"]: Region.model_validate(region).model_dump(exclude=presentation_fields) for region in after}
    changed = {identifier for identifier in old.keys() | new.keys() if old.get(identifier) != new.get(identifier)}
    old_order = [identifier for identifier in old if identifier in new]
    new_order = [identifier for identifier in new if identifier in old]
    for previous, next_id in zip(old_order, new_order):
        if previous != next_id:
            changed.update((previous, next_id))
    return changed


@dataclass
class CopyPatchPlan:
    before: dict
    updated: dict
    assessment: dict
    pages: list
    placements: list | None
    duplicates: list
    criteria: set
    changed_fields: set
    clear_snapshot: bool

    @property
    def changed(self):
        return bool(self.changed_fields or self.placements is not None)


def detach_incompatible_annotations(copy, assessment):
    regions = {region["id"]: region for region in copy["regions"]}
    for annotation in copy["annotations"]:
        key = annotation.get("criterion_id")
        region = regions.get(annotation["region_id"])
        if key and (region is None or not annotation_matches(assessment, region, key, copy)):
            annotation.update(criterion_id=None, needs_review=True)


def annotation_matches(assessment, region, key, copy=None):
    if copy is not None and assessment.get("structured_rubric"):
        item = next((item for item in assessment["rubric"] if item["id"] == key and item.get("evidence_mode") != "oral"), None)
        return bool(item and written_evidence_matches(assessment, copy, item, region))
    declared = region.get("criterion_ids", [])
    return (not declared or key in declared) and key in region_criteria(assessment, region)


def additional_evidence(assessment, copy):
    regions = [region for region in copy["regions"] if region.get("validated") and not any(
        region.get(key) for key in ("unreadable", "contradiction", "crossed_out"))]
    scopes = {region["id"]: dependent(assessment, region_criteria(assessment, region)) for region in regions}
    evidence = {}
    for item in assessment["rubric"]:
        if item.get("evidence_mode") == "oral":
            continue
        linked = linked_evidence(assessment, copy, [item])
        identifiers = [region["id"] for region in regions if not same_question_evidence(item, region)
                       and (region["id"] in linked or item["id"] in scopes[region["id"]])]
        if identifiers:
            evidence[item["id"]] = identifiers
    return evidence


def plan_copy_patch(conn, identifier, payload, author):
    body = current(conn, identifier, history=False)
    original, assessment = body["copy"], body["assessment"]
    copy = deepcopy(original)
    require_version(copy, payload.version)
    changed_questions = set()
    affected = set()
    changed_regions = set()
    previous_student = copy["student_id"]
    data = payload.model_dump(exclude_unset=True, exclude={"version", "duplicate_reason", "feedback_source"})
    for key in ("regions", "annotations", "masks", "pagination_gaps"):
        records = getattr(payload, key)
        if records is not None:
            data[key] = [record.model_dump() for record in records]
    previous_pages = [page["id"] for page in body["pages"]]
    wanted, duplicates = None, []
    pages = data.pop("page_ids", None)
    if pages is not None and pages != previous_pages:
        wanted, duplicates = placements_for(conn, assessment["id"], identifier, previous_pages, pages, payload.duplicate_reason)
        if set(pages) != set(previous_pages):
            affected.update(key for key, record in copy["decisions"].items()
                            if not (record.get("region_id") or record.get("oral_evidence_version")))
            retained = [region for region in copy["regions"] if region["page_id"] in pages]
            data.setdefault("regions", remove_orphaned_continuations(retained))
            data["feedback_needs_review"] = bool(copy["feedback"])
            if copy.get("copy_summary"):
                data["summary_needs_review"] = True
        data.setdefault("masks", [mask for mask in copy["masks"] if mask["page_id"] in pages])
        if set(pages) != set(previous_pages):
            data["complete"] = bool(data.get("complete") and (pages or not needs_written_pages(assessment)))
    elif pages is None:
        pages = previous_pages
    for nullable in ("complete", "attendance", "regions", "masks", "annotations", "feedback", "copy_summary", "pagination_gaps"):
        if nullable in data and data[nullable] is None:
            data.pop(nullable)
    if "attendance" in data and data["attendance"] not in ATTENDANCE:
        raise HTTPException(422, "État de présence inconnu.")
    if data.get("complete") and not pages and needs_written_pages(assessment):
        raise HTTPException(422, "Ajoutez au moins une page avant de confirmer la complétude.")
    gaps = data.get("pagination_gaps", copy["pagination_gaps"])
    if "pagination_gaps" in data:
        verify_pagination(assessment, gaps)
        if gaps != copy["pagination_gaps"]:
            changed_questions.update(question for entry in [*copy["pagination_gaps"], *gaps]
                                     for question in entry["questions"] or [""])
    if gaps:
        if data.get("complete") is True:
            raise HTTPException(409, "Résolvez les feuillets signalés avant de confirmer la complétude.")
        data["complete"] = False
    if "student_id" in data:
        prior = conditions_for(conn, assessment["id"], previous_student)
        target = conditions_for(conn, assessment["id"], data["student_id"])
        check_attribution(assessment, target)
        affected.update(accommodation_changes(prior["accommodations"], target["accommodations"]))
        if previous_student != data["student_id"] and copy.get("oral_evidence"):
            affected.update(copy["oral_evidence"])
            data["oral_evidence"] = {}
        if previous_student != data["student_id"] and copy.get("copy_summary"):
            data["summary_needs_review"] = True
    if "feedback" in data:
        data["feedback_needs_review"] = False
        if payload.feedback_source == "local" and not matches_local_draft(assessment, copy, data["feedback"]):
            raise HTTPException(422, "Le texte diffère du brouillon local courant. Préparez un nouvel aperçu ou enregistrez-le comme texte modifié.")
        if copy["feedback"] != data["feedback"]:
            origin = copy.get("feedback_origin", {}) if payload.feedback_source == "human" else {}
            data["feedback_origin"] = {**origin, "kind": payload.feedback_source}
    if "copy_summary" in data:
        data["summary_needs_review"] = False
        if copy.get("copy_summary", "") != data["copy_summary"]:
            data["summary_origin"] = {**copy.get("summary_origin", {}), "kind": "human"}
    if "regions" in data:
        before = {region["id"]: region for region in copy["regions"]}
        after = {region["id"]: region for region in data["regions"]}
        if len(after) != len(data["regions"]) or any(region["page_id"] not in pages for region in after.values()):
            raise HTTPException(422, "Région en double ou reliée à une page étrangère.")
        validate_region_links(assessment, data["regions"])
        for region_id, region in after.items():
            old = before.get(region_id, {})
            variant = region.get("variant_id")
            if variant and (variant, region["page_id"]) != (old.get("variant_id"), old.get("page_id")):
                one(conn, "SELECT id FROM image_transform WHERE id=? AND page_id=?", (variant, region["page_id"]),
                    "Aperçu incompatible avec la page de la région.")
        for region_id in before.keys() & after.keys():
            old, new = before[region_id], after[region_id]
            if old.get("contradiction") and not new["contradiction"] and (
                    not new["validated"] or not new["resolution"].strip() or new["resolution"] == old.get("resolution")):
                raise HTTPException(409, "Confirmez la lecture contradictoire avec un nouveau motif.")
        changed_regions = changed_region_ids(copy["regions"], data["regions"])
        affected.update(anchored_criteria(assessment, copy, changed_regions))
        for region_id in changed_regions:
            for value in (before.get(region_id), after.get(region_id)):
                if value:
                    affected.update(region_criteria(assessment, value))
        if "annotations" not in data:
            data["annotations"] = [item for item in copy["annotations"] if item["region_id"] in after]
            for item in data["annotations"]:
                if item["region_id"] in changed_regions:
                    item["needs_review"] = True
    regions = {region["id"]: region for region in data.get("regions", copy["regions"])}
    annotations = data.get("annotations")
    if annotations is not None:
        if len({item["id"] for item in annotations}) != len(annotations) or any(
                item["region_id"] not in regions for item in annotations):
            raise HTTPException(422, "L’annotation doit désigner une région de la copie.")
        previous_annotations = {item["id"]: item for item in copy["annotations"]}
        for item in annotations:
            key = item.get("criterion_id")
            if key and not annotation_matches(assessment, regions[item["region_id"]], key,
                                              {**copy, "regions": list(regions.values())}):
                previous = previous_annotations.get(item["id"], {})
                if payload.annotations is not None and (key, item["region_id"]) != (
                        previous.get("criterion_id"), previous.get("region_id")):
                    raise HTTPException(422, "Le critère ne correspond pas à la question ou à la région d’ancrage.")
                if item["region_id"] in changed_regions:
                    item.update(criterion_id=None, needs_review=True)
        if payload.annotations is not None:
            next_revision = copy["version"] + 1
            previous_origins = copy.get("annotation_origins", {})
            origins = {}
            for item in annotations:
                previous = previous_annotations.get(item["id"])
                if previous is None or Annotation.model_validate(previous) != Annotation.model_validate(item):
                    item.update(author=author, revision=next_revision)
                    if previous_origin := previous_origins.get(item["id"]):
                        origins[item["id"]] = {**previous_origin, "kind": "human"}
                else:
                    item.update({key: previous[key] for key in ("author", "revision") if key in previous})
                    if item["id"] in previous_origins:
                        origins[item["id"]] = previous_origins[item["id"]]
                if previous and (previous.get("needs_review") or item["region_id"] in changed_regions):
                    item["needs_review"] = True
            if previous_origins:
                data["annotation_origins"] = origins
    if "masks" in data:
        masks = data["masks"]
        if len({mask["page_id"] for mask in masks}) != len(masks) or any(mask["page_id"] not in pages for mask in masks):
            raise HTTPException(422, "Le masque doit désigner une page de la copie.")
    if data.get("complete") is False and copy["complete"]:
        affected.update(key for key, record in copy["decisions"].items()
                        if not (record.get("region_id") or record.get("oral_evidence_version")))
    changed_fields = {key for key, value in data.items() if copy.get(key) != value}
    copy.update(data)
    criteria = dependent(assessment, affected | {item["id"] for item in assessment["rubric"]
                         if item.get("evidence_mode") != "oral"
                         and ("" in changed_questions or item["question"] in changed_questions)})
    if changed_fields or wanted is not None:
        invalidate(copy, criteria)
    if "feedback" in data:
        copy["feedback_needs_review"] = False
    if "copy_summary" in data:
        copy["summary_needs_review"] = False
    clear_snapshot = bool(changed_fields - {"masks", "regions"} or changed_regions or wanted is not None)
    return CopyPatchPlan(body, copy, assessment, body["pages"] if wanted is None else wanted,
                         wanted, duplicates, criteria, changed_fields, clear_snapshot)


def describe_copy_patch(conn, identifier, payload, plan):
    from .assistance import still_current

    before, after = plan.before["copy"], plan.updated
    projected = {**plan.before, "copy": {**after, "version": before["version"] + int(plan.changed)},
                 "pages": plan.pages, "student": student_for(conn, after["assessment_id"], after["student_id"])}
    conditions = conditions_for(conn, after["assessment_id"], after["student_id"])
    projected["copy"]["accommodations"] = conditions["accommodations"]
    jobs = []
    for job in conn.execute("""SELECT id,kind,payload,state,attempt,sent FROM job WHERE target=?
        AND kind IN ('read','grade','verify','read_local','python_check')
        AND state IN ('queued','running','paused','pausing','cancelling') ORDER BY id""", (identifier,)):
        entry = load(job["payload"])
        if job["kind"] == "python_check":
            expected = entry["code"]
            affected = (validated_code(before, entry["region_id"]) == expected
                        and validated_code(after, entry["region_id"]) != expected)
        elif isinstance(entry.get("plan"), dict):
            affected = (still_current(None, conn, identifier, entry["plan"], body=plan.before)
                        and not still_current(None, conn, identifier, entry["plan"], body=projected))
        else:
            continue
        if affected:
            jobs.append({key: job[key] for key in ("id", "kind", "state", "attempt", "sent")})
    existing = {item["id"]: item for item in before["annotations"]}
    kept = {item["id"] for item in after["annotations"]}
    obsolete = before["final_id"] if plan.clear_snapshot else None
    impact = {
        "criteria": sorted(plan.criteria),
        "decisions_to_review": sorted(key for key in plan.criteria if before["decisions"].get(key) != after["decisions"].get(key)),
        "decisions_retained": sorted(before["decisions"].keys() - plan.criteria),
        "proposals_to_review": sorted(key for key in plan.criteria if before["proposals"].get(key) != after["proposals"].get(key)),
        "annotations_to_review": sorted(item["id"] for item in after["annotations"]
                                        if item.get("needs_review") and not existing.get(item["id"], {}).get("needs_review")),
        "annotations_removed": sorted(existing.keys() - kept),
        "annotations_unlinked": sorted(item["id"] for item in after["annotations"]
                                       if existing.get(item["id"], {}).get("criterion_id") and not item.get("criterion_id")),
        "feedback_to_review": bool(after["feedback_needs_review"] and not before["feedback_needs_review"]),
        "obsolete_snapshot": obsolete,
        "report_changed": bool(obsolete or plan.changed_fields & {"student_id", "attendance", "complete"}
                               or before["score"] != score(plan.assessment, after)),
        "jobs": jobs,
    }
    basis = [identifier, plan.assessment["version"], conditions["version"], payload.model_dump(exclude_unset=True), impact]
    impact["token"] = hashlib.sha256(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return impact


def patch_copy(conn, identifier, payload, *, author="session_locale", impact_token=None, reason=None):
    plan = plan_copy_patch(conn, identifier, payload, author)
    if impact_token is not None and impact_token != describe_copy_patch(conn, identifier, payload, plan)["token"]:
        raise HTTPException(409, "L’aperçu a changé. Recalculez les impacts avant de confirmer.")
    if not plan.changed:
        return current(conn, identifier)
    copy, assessment = plan.updated, plan.assessment
    if plan.placements is not None:
        write_placements(conn, identifier, plan.placements, plan.duplicates, payload.duplicate_reason)
    previous_student = plan.before["copy"]["student_id"]
    if previous_student != copy["student_id"] and previous_student:
        other = conn.execute("""SELECT data FROM submission WHERE assessment_id=? AND student_id=? AND id<>?
            ORDER BY attempt DESC LIMIT 1""", (assessment["id"], previous_student, identifier)).fetchone()
        old_attendance = load(other["data"])["attendance"] if other else (
            copy["attendance"] if copy["attendance"] in {"absent", "exempt", "not_submitted"} else "not_imported")
        update_roster_attendance(conn, assessment["id"], previous_student, old_attendance)
    if copy["student_id"] is not None:
        update_roster_attendance(conn, assessment["id"], copy["student_id"], copy["attendance"])
    persist(conn, copy, "retouche", invalidate_snapshot=plan.clear_snapshot, author=author, reason=reason)
    return current(conn, identifier)


def oral_basis(item):
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save_oral_evidence(conn, identifier, criterion_id, payload, *, author):
    copy = get_copy(conn, identifier)
    require_version(copy, payload.version)
    assessment = get_assessment(conn, copy["assessment_id"])
    item = criterion(assessment, criterion_id)
    if item.get("evidence_mode") != "oral":
        raise HTTPException(422, "Choisissez un critère de réponse orale défini dans le barème.")
    if copy["student_id"] is None or copy["attendance"] != "present":
        raise HTTPException(409, "Confirmez l’identité et la présence avant d’enregistrer le constat.")
    observations = copy.setdefault("oral_evidence", {})
    previous = observations.get(criterion_id, {})
    evidence = {"observed_on": payload.observed_on.isoformat(), "response": payload.response, "basis": oral_basis(item)}
    if previous and all(previous[key] == value for key, value in evidence.items()):
        return current(conn, identifier)
    observations[criterion_id] = {**evidence, "version": copy["version"] + 1,
                                  "author": author, "confirmed_at": now(), "rubric_version": assessment["version"]}
    invalidate(copy, dependent(assessment, {criterion_id}))
    persist(conn, copy, "constat de réponse orale", author=author)
    return current(conn, identifier)


def record_decision(conn, identifier, payload, *, author="session_locale"):
    copy = get_copy(conn, identifier)
    require_version(copy, payload.version)
    assessment = get_assessment(conn, copy["assessment_id"])
    item = criterion(assessment, payload.criterion_id)
    points = check_points(item, payload.points)
    motive = payload.motive.strip()
    structured = bool(assessment.get("structured_rubric"))
    if (points is not None or payload.neutralized) and item["id"] in reference_blocked(assessment):
        raise HTTPException(409, "Arbitrez les références applicables avant d’attribuer des points ou de neutraliser le critère.")
    if points is not None and item["id"] in blocked(assessment, copy):
        raise HTTPException(409, "Arbitrez la lecture déterminante avant d’attribuer des points.")
    if payload.neutralized and (points is not None or not motive or not copy["complete"] or copy["attendance"] != "present"):
        raise HTTPException(422, "La neutralisation exige une copie complète, aucun point et un motif.")
    if points is not None and not motive:
        raise HTTPException(422, "Renseignez le motif de votre décision.")
    evidence_version = payload.oral_evidence_version
    region = None
    pages = page_records(conn, identifier) if structured and item.get("evidence_mode") != "oral" else []
    if item.get("evidence_mode") == "oral":
        proof = copy.get("oral_evidence", {}).get(item["id"])
        if payload.region_id or (points is not None and (not proof or evidence_version != proof["version"]
                                 or proof["basis"] != oral_basis(item))):
            raise HTTPException(422, "Sélectionnez le constat oral confirmé pour la version de ce critère.")
        if points is None:
            evidence_version = None
    else:
        if evidence_version is not None:
            raise HTTPException(422, "Ce critère se réfère à la preuve écrite définie dans le barème.")
        proof_copy = ({**copy, "page_ids": [page["id"] for page in pages],
                       "blank_page_ids": [page["id"] for page in pages if page["role"] == "blank"],
                       "pagination_warnings": pagination_warnings(pages)} if structured else copy)
        region = corroborate(proof_copy, item, points, payload.region_id, motive=motive, assessment=assessment)
    if payload.error_kind and (not (payload.region_id or evidence_version) or points is None or decimal(points) >= decimal(item["max"])):
        raise HTTPException(422, "La catégorie d’erreur exige une difficulté évaluée avec une preuve.")
    previous = copy["decisions"].get(item["id"], {})
    data = {"points": points, "region_id": payload.region_id, "motive": motive,
            "status": "neutralise" if payload.neutralized else "evalue" if points is not None else "non_evalue",
            "date": now(), "author": author, "rubric_version": assessment["version"]}
    if payload.error_kind:
        data["error_kind"] = payload.error_kind
    if evidence_version is not None:
        data["oral_evidence_version"] = evidence_version
    if structured and region:
        page = next((page for page in pages if page["id"] == region["page_id"]), None)
        if page is None:
            raise HTTPException(422, "La région ne correspond plus à une page de la copie.")
        data.update(reading_revision=copy["version"], proof_page=assembled_proof(page))
    copy["decisions"][item["id"]] = data
    if score(assessment, copy)["conflicts"]:
        raise HTTPException(422, "Ces critères ne peuvent pas cumuler des points.")
    if previous and (previous.get("points"), previous.get("status")) != (data["points"], data["status"]):
        invalidate(copy, dependent(assessment, {item["id"]}) - {item["id"]})
    if previous and copy["feedback"] and any(
            previous.get(key) != data.get(key) for key in ("points", "status", "region_id", "motive", "error_kind",
                                                          "oral_evidence_version")):
        copy["feedback_needs_review"] = True
    if copy.get("copy_summary") and any(
            previous.get(key) != data.get(key) for key in ("points", "status", "region_id", "motive", "error_kind",
                                                          "oral_evidence_version")):
        copy["summary_needs_review"] = True
    persist(conn, copy, "décision", author=author)
    return current(conn, identifier)


def restore_decision(conn, identifier, old_version, criterion_id, version, *, author):
    body = current(conn, identifier, history=False)
    copy, assessment = body["copy"], body["assessment"]
    require_version(copy, version)
    old = load(one(conn, "SELECT data FROM copy_revision WHERE copy_id=? AND version=?",
                   (identifier, old_version))["data"])
    decision = old["decisions"].get(criterion_id)
    if not decision or decision["status"] not in {"evalue", "non_evalue", "neutralise"}:
        raise HTTPException(409, "Cette révision ne contient pas de décision applicable pour ce critère.")
    page_key = lambda page: (page["id"], page["digest"])
    if (decision.get("rubric_version") != assessment["version"]
            or any(copy[key] != old.get(key) for key in ("student_id", "attendance", "complete"))
            or old.get("conditions") != conditions_for(conn, assessment["id"], copy["student_id"])
            or (decision.get("oral_evidence_version") is not None and
                old.get("oral_evidence", {}).get(criterion_id) != copy.get("oral_evidence", {}).get(criterion_id))
            or list(map(page_key, old["pages"])) != list(map(page_key, body["pages"]))
            or changed_region_ids(old["regions"], copy["regions"])):
        raise HTTPException(409, "La copie, sa lecture ou son barème ont changé. Examinez la décision précédente avant de noter.")
    result = record_decision(conn, identifier, DecisionInput(
        version=version, criterion_id=criterion_id, points=decision["points"], region_id=decision["region_id"],
        motive=decision["motive"], neutralized=decision["status"] == "neutralise",
        error_kind=decision.get("error_kind"), oral_evidence_version=decision.get("oral_evidence_version")), author=author)
    audit(conn, "restauration de décision", identifier, {"restored_version": old_version,
                                                        "criterion_id": criterion_id, "author": author})
    return result


def confirm_annotation(conn, identifier, annotation_id, version, *, author):
    copy = get_copy(conn, identifier)
    require_version(copy, version)
    annotation = next((item for item in copy["annotations"] if item["id"] == annotation_id), None)
    if annotation is None:
        raise HTTPException(404, "Annotation introuvable.")
    if annotation.pop("needs_review", False):
        persist(conn, copy, "annotation confirmée", author=author)
    return current(conn, identifier)


def finalize(conn, identifier, version, *, author="session_locale"):
    data = current(conn, identifier, history=False)
    copy = data["copy"]
    require_version(copy, version)
    if copy["final_id"]:
        return final_snapshot(conn, identifier)
    if copy.get("variant_needs_review"):
        raise HTTPException(409, "Confirmez les conditions de la variante après la dissociation de la source.")
    if copy["score"]["grade"] is None:
        raise HTTPException(409, "La copie comporte des critères non renseignés ou une attribution, présence ou lecture à vérifier.")
    if copy["feedback_warnings"]:
        raise HTTPException(409, "Reformulez l’appréciation à partir des éléments observables signalés.")
    if copy["feedback_needs_review"]:
        raise HTTPException(409, "Relisez et enregistrez l’appréciation après la modification de la copie ou de sa correction.")
    if copy.get("summary_needs_review") or copy.get("summary_warnings"):
        raise HTTPException(409, "Relisez et enregistrez le bilan de copie avant validation.")
    if any(annotation.get("needs_review") for annotation in copy["annotations"]):
        raise HTTPException(409, "Confirmez les annotations dépendantes des éléments modifiés.")
    stamp = now()
    row = one(conn, "INSERT INTO snapshot(copy_id,created_at,data) VALUES (?,?,'{}') RETURNING id", (identifier, stamp))
    frozen_copy = {**copy, "pages": data["pages"], "finalized": True}
    snapshot = {"schema_version": "1.0", "id": row["id"], "created_at": stamp,
                "assessment": data["assessment"], "student": data["student"], "copy": frozen_copy, "score": copy["score"],
                "status": "validée", "author": author}
    conditions = conditions_for(conn, copy["assessment_id"], copy["student_id"])
    if conditions.get("pap_application_version"):
        snapshot["pap_application_version"] = conditions["pap_application_version"]
    conn.execute("UPDATE snapshot SET data=? WHERE id=?", (dump(snapshot), row["id"]))
    copy["final_id"] = row["id"]
    persist(conn, copy, "finalisation", invalidate_snapshot=False, author=author)
    return snapshot


def final_snapshot(conn, identifier, snapshot_id=None):
    if snapshot_id:
        row = one(conn, "SELECT data FROM snapshot WHERE id=? AND copy_id=?", (snapshot_id, identifier))
        historical = load(row["data"])
        if snapshot_id != get_copy(conn, identifier)["final_id"]:
            historical["status"] = "stale"
        return historical
    copy = get_copy(conn, identifier)
    if not copy["final_id"]:
        raise HTTPException(409, "Validez la version courante avant l’export.")
    row = one(conn, "SELECT data FROM snapshot WHERE id=?", (copy["final_id"],))
    return load(row["data"])
