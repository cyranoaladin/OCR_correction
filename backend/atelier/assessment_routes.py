import csv
import hashlib
import io
import json
import tempfile
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from werkzeug.http import parse_etags

from .idempotency import Mutation, MutationKey, replay_job
from .api_feedback import router as api_feedback_router
from .assembly import CopyPlacement, PagePlacement, assemble, filename_matches, router as assembly_router
from .circuit_preparation import assert_ancienne_copie, assert_circuit_non_actif, circuit_actif
from .circuit_runtime import charger_module
from .assessment_zip import (KIND as ZIP_JOB, KIND_COPY as PDF_JOB, copy_document, export_status, open_export,
                             request_export, snapshot_rows, write_zip)
from .copies import (PAGE_SQL, CopyInput, CopyPatch, OralEvidenceInput, confirm_annotation, create_copy, current, current_copy_work, describe_copy_patch,
                     detach_incompatible_annotations, finalize, get_assessment, get_copy,
                     invalidate, page_record, page_records, patch_copy, persist, plan_copy_patch, record_decision, restore_decision,
                     save_oral_evidence, update_roster_attendance)
from .curriculum import catalog, objective_labels, select
from .documents import DocumentError, _safe_name, limits, masked_page, prepare_upload, store_blob
from .exports import snapshot_csv, snapshot_pdf
from .grading import DecisionInput, RubricInput, decimal, dependent, display, region_criteria, validate_rubric
from .publication import publication, publish
from .question_references import QuestionId, QuestionReference, validate_question_references
from .reference_review import (MAX_RUBRIC_BYTES, StructuredReview, parse_local, prepare_review,
                               review_token, source_preview)
from .rubric_coherence import reference_status, rubric_coherence
from .school import ATTENDANCE, PROFILES
from .store import all_rows, audit, dump, load, now, one, require_version

router = APIRouter()
router.include_router(assembly_router)
router.include_router(api_feedback_router)


class AssessmentInput(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    date: date
    profile: str = Field(min_length=1, max_length=100)
    group_id: int
    variant: str = Field(default="A", min_length=1, max_length=30)
    session: Literal["initiale", "rattrapage"] = "initiale"


class AssessmentRubricInput(RubricInput):
    question_references: dict[QuestionId, QuestionReference] | None = Field(default=None, max_length=200)
    structured_rubric: StructuredReview | None = None


class Version(BaseModel):
    version: int


class RescanRequest(Version):
    reason: str = Field(min_length=1, max_length=1000)


class RescanResolution(RescanRequest):
    replacement_page_id: int = Field(ge=1)
    replacement_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class BatchValidate(BaseModel):
    versions: dict[int, int] = Field(min_length=1, max_length=100)


class Rotate(BaseModel):
    rotation: Literal[0, 90, 180, 270]
    expected_rotation: Literal[0, 90, 180, 270]


class Presence(Version):
    attendance: str


def create_assessment(conn, payload):
    if payload.profile not in PROFILES:
        raise HTTPException(422, "Profil d’enseignement inconnu.")
    group = one(conn, "SELECT year FROM school_group WHERE id=?", (payload.group_id,))
    curriculum = select(payload.profile, group["year"])
    if not payload.title.strip():
        raise HTTPException(422, "Titre d’évaluation vide.")
    result = one(conn, """INSERT INTO assessment(group_id,title,date,profile,variant,curriculum)
        VALUES (?,?,?,?,?,?) RETURNING id""",
                 (payload.group_id, payload.title.strip(), payload.date.isoformat(), payload.profile,
                  payload.variant, dump(curriculum)))
    assessment = get_assessment(conn, result["id"])
    if payload.session != "initiale":
        assessment["session"] = payload.session
    for student in all_rows(conn, """SELECT s.id,s.student_id,s.nom,s.prenom FROM enrollment e
            JOIN student s ON e.student_id=s.id WHERE e.group_id=?""", (payload.group_id,)):
        conn.execute("INSERT INTO roster(assessment_id,student_id,identity) VALUES (?,?,?)",
                     (assessment["id"], student["id"], dump(student)))
    conn.execute("INSERT INTO assessment_revision VALUES (?,?,?)",
                 (assessment["id"], assessment["version"], dump(assessment)))
    return assessment


def rubric_impact(conn, assessment, payload, *, blobs=None):
    if "expected_maximum" not in payload.model_fields_set and assessment.get("expected_maximum") is not None:
        payload = payload.model_copy(update={"expected_maximum": assessment["expected_maximum"]})
    validate_rubric(payload)
    require_version(assessment, payload.version)
    rubric = [item.model_dump() for item in payload.rubric]
    allowed_objectives = objective_labels((assessment.get("curriculum") or {}).get("id"))
    for item in rubric:
        selected_objective = item.get("objective_id")
        if selected_objective is not None:
            if selected_objective not in allowed_objectives:
                raise HTTPException(422, f"L’objectif du critère {item['id']} n’appartient pas au référentiel de cette évaluation.")
            item["skill"] = allowed_objectives[selected_objective]
    previous_references = assessment.get("question_references", {})
    submitted = getattr(payload, "question_references", None)
    references = previous_references if submitted is None else {key: value.model_dump() for key, value in submitted.items()}
    review = getattr(payload, "structured_rubric", None)
    validate_question_references(conn, assessment["id"], rubric, references,
                                 linked_files=[item.file_id for item in review.document_roles
                                               if item.role in {"subject", "reference"}] if review else ())
    before = {item["id"]: item for item in assessment["rubric"]}
    after = {item["id"]: item for item in rubric}
    changes = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    sources_changed = (payload.subject, payload.reference) != (assessment["subject"], assessment["reference"])
    if sources_changed or bool(references) != bool(previous_references):
        changes = before.keys() | after.keys()
    else:
        changed_questions = {key for key in previous_references.keys() | references.keys()
                             if previous_references.get(key) != references.get(key)}
        changes.update(item["id"] for item in [*assessment["rubric"], *rubric] if item["question"] in changed_questions)
    updated = {**assessment, "rubric": rubric, "subject": payload.subject, "reference": payload.reference,
               "rounding": payload.rounding}
    if references:
        updated["question_references"] = references
    else:
        updated.pop("question_references", None)
    if payload.expected_maximum is not None:
        updated["expected_maximum"] = display(decimal(payload.expected_maximum).normalize())
    else:
        updated.pop("expected_maximum", None)
    if review is not None:
        preview = source_preview(conn, blobs, assessment["id"], review.source_id)
        structured = prepare_review(conn, updated, preview, review)
        previous = assessment.get("structured_rubric", {})
        if {key: value for key, value in previous.items() if key not in {"confirmed_at", "confirmed_by"}} == structured:
            structured = previous
        updated["structured_rubric"] = structured
        updated["reference_sources"] = [{"id": preview["source_id"], "kind": "rubric_json", "digest": preview["digest"]}]
        for item in structured["document_roles"]:
            source = {"id": item["file_id"], "kind": item["role"], "digest": item["digest"]}
            if source not in updated["reference_sources"]:
                updated["reference_sources"].append(source)
        if any(previous.get(key) != structured.get(key) for key in ("rules", "data", "unit", "allow_cross_question_evidence")):
            changes = before.keys() | after.keys()
        else:
            affected_questions = set(previous["blocked_questions"]) ^ set(structured["blocked_questions"])
            for key in previous["question_exercises"].keys() | structured["question_exercises"].keys():
                if previous["question_exercises"].get(key) != structured["question_exercises"].get(key):
                    affected_questions.add(key)
            for key in previous["arbitrations"].keys() | structured["arbitrations"].keys():
                if previous["arbitrations"].get(key) != structured["arbitrations"].get(key):
                    affected_questions.update(structured["question_exercises"] if key == "__evaluation__" else (key,))
            if previous["document_roles"] != structured["document_roles"]:
                for before_roles, after_roles in ((previous["document_roles"], structured["document_roles"]),
                                                  (structured["document_roles"], previous["document_roles"])):
                    for role in before_roles:
                        if role not in after_roles:
                            affected_questions.update(role.get("questions") or structured["question_exercises"])
            changes.update(item["id"] for item in [*assessment["rubric"], *rubric] if item["question"] in affected_questions)
    impacted = dependent(assessment, changes) | dependent(updated, changes)
    return updated, sorted(impacted), sources_changed or updated != assessment


def updated_region_scopes(assessment, regions):
    for region in regions:
        declared = region.get("criterion_ids", [])
        if declared:
            possible = region_criteria(assessment, {**region, "criterion_ids": []})
            remaining = [key for key in declared if key in possible]
            if remaining != declared:
                yield region, remaining, set(remaining) or possible


def grading_basis_changed(previous, updated):
    return any(previous.get(key) != updated.get(key) for key in
               ("rubric", "subject", "reference", "rounding", "question_references", "structured_rubric"))


def structured_impacts(conn, assessment, updated, affected, rows):
    before = {item["id"]: item for item in assessment["rubric"]}
    after = {item["id"]: item for item in updated["rubric"]}
    changes = []
    for key in dict.fromkeys([*after, *before]):
        left, right = before.get(key), after.get(key)
        if left == right:
            continue
        if left is None or right is None:
            fields = [{"field": "presence", "before": left is not None, "after": right is not None}]
        else:
            fields = [{"field": field, "before": left.get(field), "after": right.get(field)}
                      for field in sorted(left.keys() | right.keys()) if left.get(field) != right.get(field)]
        changes.append({"criterion_id": key, "fields": fields})
    affected = set(affected)
    copies = []
    for row in rows:
        data = load(row["data"])
        copies.append({"id": row["id"], "version": row["version"], "snapshot_id": row["final_id"],
                       "proposals": sorted(affected.intersection(data.get("proposals", {}))),
                       "decisions": sorted(affected.intersection(data.get("decisions", {}))),
                       "annotations": [item["id"] for item in data.get("annotations", [])
                                       if item.get("criterion_id") in affected],
                       "feedback": bool(data.get("feedback") or data.get("copy_summary") or data.get("feedback_drafts"))})
    subjects = all_rows(conn, """SELECT j.id,j.kind,j.state FROM job j
        WHERE j.state IN ('queued','running','paused','pausing','cancelling','unknown') AND
          ((j.kind='assessment_zip' AND j.target=?) OR (j.target IN
            (SELECT id FROM submission WHERE assessment_id=?) AND j.kind IN ('grade','verify','feedback','copy_pdf')))
        ORDER BY j.id""", (assessment["id"], assessment["id"])) if rows else []
    return {"changes": changes, "copy_impacts": copies, "jobs": subjects}


def rubric_copy_rows(conn, assessment, updated):
    if not grading_basis_changed(assessment, updated):
        return []
    return all_rows(conn, "SELECT id,version,final_id,data FROM submission WHERE assessment_id=? ORDER BY id", (assessment["id"],))


def update_rubric(conn, identifier, payload, *, blobs=None, author="session_locale"):
    assessment = get_assessment(conn, identifier)
    updated, impacted, changed = rubric_impact(conn, assessment, payload, blobs=blobs)
    review = getattr(payload, "structured_rubric", None)
    if review is not None:
        if not review.confirmed:
            raise HTTPException(422, "Confirmez la revue groupée des règles et crédits préparés avant activation.")
        effect = structured_impacts(conn, assessment, updated, impacted, rubric_copy_rows(conn, assessment, updated))
        if review.activation_token != review_token(updated, effect):
            raise HTTPException(409, "Le dossier a changé. Contrôlez de nouveau la cohérence avant activation.")
        if updated["structured_rubric"] != assessment.get("structured_rubric"):
            updated["structured_rubric"]["confirmed_at"] = now()
            updated["structured_rubric"]["confirmed_by"] = author
    elif isinstance(payload, AssessmentRubricInput) and assessment.get("structured_rubric") and changed:
        raise HTTPException(409, "Rouvrez le dossier JSON actif et contrôlez la cohérence avant d’enregistrer les modifications.")
    if not changed:
        return assessment
    updated["version"] += 1
    conn.execute("UPDATE assessment SET version=?, subject=?, reference=?, rubric=?, rounding=? WHERE id=?",
                 (updated["version"], updated["subject"], updated["reference"], dump(updated["rubric"]),
                  updated["rounding"], identifier))
    conn.execute("INSERT INTO assessment_revision VALUES (?,?,?)", (identifier, updated["version"], dump(updated)))
    if grading_basis_changed(assessment, updated):
        for row in conn.execute("SELECT id FROM submission WHERE assessment_id=?", (identifier,)).fetchall():
            copy = get_copy(conn, row["id"])
            scope_changes = set()
            for region, remaining, keys in updated_region_scopes(updated, copy["regions"]):
                region.update(criterion_ids=remaining, validated=False, impact=max(1, region.get("impact", 0)),
                              issue="Le barème a changé le rattachement de cette région.")
                scope_changes.update(keys)
            invalidate(copy, set(impacted) | dependent(updated, scope_changes))
            detach_incompatible_annotations(copy, updated)
            persist(conn, copy, "changement du barème ou des références")
    audit(conn, "références", identifier, {"version": updated["version"], "criteria": impacted})
    return updated


@router.get("/curriculum")
def curriculum_catalog():
    return catalog()


@router.post("/assessments")
def assessment_create(request: Request, payload: AssessmentInput, key: MutationKey = None):
    mutation = Mutation.for_request(key, "assessments", payload.model_dump(mode="json"), "assessment")
    with request.app.state.store.transaction(write=True) as conn:
        previous = mutation.replay(conn)
        if previous is not None:
            return get_assessment(conn, previous)
        assessment = create_assessment(conn, payload)
        mutation.record(conn, assessment["id"])
        return assessment


@router.get("/assessments/{identifier}")
def assessment_get(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        assessment = get_assessment(conn, identifier)
        group = one(conn, "SELECT id,year,name FROM school_group WHERE id=?", (assessment["group_id"],))
        group.update({key: (assessment["curriculum"] or {}).get(key) for key in ("level", "discipline")})
        copies = [current(conn, row["id"], history=False)["copy"] for row in all_rows(
            conn, "SELECT id FROM submission WHERE assessment_id=? ORDER BY id", (identifier,))]
        pages = all_rows(conn, PAGE_SQL + " WHERE f.assessment_id=? AND f.kind='scan' ORDER BY f.id,p.number", (identifier,))
        source_sizes = {row["id"]: row["byte_count"] for row in all_rows(
            conn, "SELECT id,byte_count FROM source_file WHERE assessment_id=? AND kind='scan'", (identifier,))}
        for page in pages:
            page["source_bytes"] = source_sizes[page["file_id"]]
        documents = all_rows(conn, """SELECT f.*,count(p.id) AS pages FROM source_file f
                              LEFT JOIN source_page p ON f.id=p.file_id
                              WHERE f.assessment_id=? AND f.kind<>'scan' GROUP BY f.id ORDER BY f.id""", (identifier,))
        for doc in documents:
            if doc["kind"] == "rubric_json":
                doc.pop("text_draft", None)
            doc["page_ids"] = [row["id"] for row in all_rows(conn, "SELECT id FROM source_page WHERE file_id=? ORDER BY number", (doc["id"],))]
        roster = [{**load(row["identity"]), "attendance": row["attendance"], "condition_version": row["condition_version"]}
                  for row in all_rows(conn, "SELECT identity,attendance,condition_version FROM roster WHERE assessment_id=? ORDER BY student_id",
                                      (identifier,))]
        filename_matches(pages, roster)
        return {"assessment": assessment, "group": group, "copies": copies, "pages": pages, "documents": documents, "roster": roster,
                "circuit_active": circuit_actif(conn, identifier),
                "reference_status": reference_status(assessment)}


@router.get("/workspaces/{workspace}/workflow")
def workspace_workflow(request: Request, workspace: int):
    with request.app.state.store.transaction() as conn:
        rows = all_rows(conn, """SELECT a.id FROM assessment a JOIN school_group g ON g.id=a.group_id
                                 WHERE g.workspace_id=? ORDER BY a.date DESC,a.id DESC""", (workspace,))
        assessments = []
        for row in rows:
            identifier = row["id"]
            status = reference_status(get_assessment(conn, identifier))
            copies = all_rows(conn, "SELECT id FROM submission WHERE assessment_id=?", (identifier,))
            stages = dict.fromkeys(("assignment_pending", "conditions_pending", "assembly_pending", "reading_pending",
                                    "correction_pending", "return_pending", "exports_ready", "outside_correction",
                                    "circuit_copies", "circuit_to_prepare"), 0)
            if circuit_actif(conn, identifier):
                stages["circuit_copies"] = conn.execute(
                    "SELECT count(*) FROM circuit_copy_source WHERE assessment_id=?", (identifier,)).fetchone()[0]
                stages["circuit_to_prepare"] = len(copies) - stages["circuit_copies"]
            else:
                for item in copies:
                    copy = current(conn, item["id"], history=False)["copy"]
                    stages[current_copy_work(copy)] += 1
            assessments.append({"id": identifier, "copies": len(copies),
                                "references_missing": not status["rubric"],
                                "missing_references": sum(bool(item["missing"]) for item in status["questions"]),
                                "reference_warnings": len(status["warnings"]), **stages})
    return {"workspace": workspace, "assessments": assessments}


@router.put("/assessments/{identifier}/roster/{student_id}")
def set_attendance(request: Request, identifier: int, student_id: int, payload: Presence):
    if payload.attendance not in ATTENDANCE:
        raise HTTPException(422, "État de présence inconnu.")
    with request.app.state.store.transaction(write=True) as conn:
        row = one(conn, "SELECT * FROM roster WHERE assessment_id=? AND student_id=?", (identifier, student_id))
        require_version({"version": row["condition_version"]}, payload.version)
        for item in all_rows(conn, "SELECT id FROM submission WHERE assessment_id=? AND student_id=?", (identifier, student_id)):
            copy = get_copy(conn, item["id"])
            patch_copy(conn, item["id"], CopyPatch(version=copy["version"], attendance=payload.attendance))
        update_roster_attendance(conn, identifier, student_id, payload.attendance)
        updated = one(conn, "SELECT condition_version FROM roster WHERE assessment_id=? AND student_id=?", (identifier, student_id))
        return {**load(row["identity"]), "attendance": payload.attendance, **updated}


@router.post("/assessments/{identifier}/rubric/impact")
def preview_rubric(request: Request, identifier: int, payload: AssessmentRubricInput):
    store = request.app.state.store
    with store.transaction() as conn:
        assessment = get_assessment(conn, identifier)
        updated, affected, _ = rubric_impact(conn, assessment, payload, blobs=store.blobs)
        rows = rubric_copy_rows(conn, assessment, updated)
        scope_changes = {key for row in rows for _, _, keys in updated_region_scopes(updated, load(row["data"])["regions"])
                         for key in keys}
        response = {"criteria": sorted(set(affected) | dependent(updated, scope_changes)),
                "copies": [{key: row[key] for key in ("id", "final_id")} for row in rows],
                "coherence": rubric_coherence(updated)}
        if payload.structured_rubric is not None:
            review = updated["structured_rubric"]
            effect = structured_impacts(conn, assessment, updated, affected, rows)
            response.update(effect, activation_token=review_token(updated, effect),
                            document_findings=review["document_findings"], blocked_questions=review["blocked_questions"])
        return response


@router.put("/assessments/{identifier}/rubric")
def rubric_save(request: Request, identifier: int, payload: AssessmentRubricInput):
    store = request.app.state.store
    with store.transaction(write=True) as conn:
        return update_rubric(conn, identifier, payload, blobs=store.blobs, author=request.app.state.review_actor)


@router.post("/assessments/{identifier}/structured-rubrics")
def upload_structured_rubric(request: Request, identifier: int, file: UploadFile = File(...)):
    from .privacy import residual_source

    store = request.app.state.store
    raw = file.file.read(MAX_RUBRIC_BYTES + 1)
    try:
        name = _safe_name(file.filename or "bareme.json")
    except DocumentError as error:
        raise HTTPException(422, str(error)) from None
    imported = parse_local(raw)
    digest = hashlib.sha256(raw).hexdigest()
    with publication(store, f"upload-{identifier}") as staged:
        store_blob(staged, raw)
        with store.transaction(write=True) as conn:
            get_assessment(conn, identifier)
            if residual_source(conn, identifier, digest, document_kind="rubric_json"):
                raise HTTPException(409, "Cette source appartient à un dossier supprimé ou dissocié.")
            current = conn.execute("""SELECT id FROM source_file WHERE assessment_id=? AND kind='rubric_json'
                AND digest=?""", (identifier, digest)).fetchone()
            publish(store.blobs, staged)
            if current is None:
                current = one(conn, """INSERT INTO source_file(assessment_id,kind,name,digest,byte_count,text_draft)
                    VALUES (?,'rubric_json',?,?,?,?) RETURNING id""", (identifier, name, digest, len(raw), dump(imported)))
                audit(conn, "dépôt d’un barème JSON", identifier, {"source_id": current["id"], "digest": digest})
            return source_preview(conn, store.blobs, identifier, current["id"])


@router.get("/assessments/{identifier}/structured-rubrics/{source_id}")
def get_structured_rubric(request: Request, identifier: int, source_id: int):
    store = request.app.state.store
    with store.transaction() as conn:
        return source_preview(conn, store.blobs, identifier, source_id)


@router.post("/assessments/{identifier}/rubric/import")
def parse_rubric(file: UploadFile = File(...)):
    raw = file.file.read(512_001)
    if len(raw) > 512_000:
        raise HTTPException(413, "Le barème dépasse 512 ko.")
    try:
        text = raw.decode("utf-8-sig")
        if (file.filename or "").lower().endswith(".json"):
            result = json.loads(text)
        else:
            separator = csv.Sniffer().sniff(text[:2048], delimiters=";,\t").delimiter
            result = list(csv.DictReader(io.StringIO(text), delimiter=separator))
        if not isinstance(result, list) or not all(isinstance(x, dict) for x in result):
            raise ValueError
        parsed = RubricInput(version=1, rubric=result)
        validate_rubric(parsed)
        return [item.model_dump() for item in parsed.rubric]
    except (UnicodeError, ValueError, csv.Error):
        raise HTTPException(422, "Fournissez un tableau JSON ou un CSV UTF-8 avec id, question, label et max.") from None


def enqueue_file(store, identifier, file, kind, key=None):
    from .jobs import enqueue
    from .privacy import has_import_purge_guard, residual_source, validate_import_against_purge

    maximum = limits()["upload_bytes"]
    data = file.file.read(maximum + 1)
    if len(data) > maximum:
        raise HTTPException(413, f"Fichier trop volumineux. Maximum {maximum // 1048576} Mio.")
    if not data:
        raise HTTPException(422, "Fichier vide.")
    name = (file.filename or "document")[:240]
    fingerprint = hashlib.sha256(data).hexdigest()
    mutation = Mutation.for_request(key, ["upload", identifier, kind], [name, fingerprint], "job")
    if key is not None:
        with store.transaction() as conn:
            previous = replay_job(conn, mutation)
            if previous is not None:
                return previous
    with publication(store, f"upload-{identifier}") as staged:
        digest = store_blob(staged, data)
        with store.transaction() as conn:
            get_assessment(conn, identifier)
            if residual_source(conn, identifier, digest, document_kind=kind):
                raise HTTPException(409, "Cette source appartient à un dossier supprimé ou dissocié. Le réimport identique est bloqué.")
            needs_screening = has_import_purge_guard(conn, identifier, kind)
        records = None
        if needs_screening:
            # Le flux entrant peut contenir une page effacée dans un nouveau conteneur.
            # Aucun octet de cet import n'est encore accessible dans le CAS.
            try:
                with tempfile.TemporaryDirectory(prefix="validation-", dir=staged) as inspection:
                    records = prepare_upload(name, data, Path(inspection), private_workspace=True,
                                             extract_text=kind != "scan")
            except DocumentError as error:
                raise HTTPException(422, str(error)) from None
        with store.transaction(write=True) as conn:
            previous = replay_job(conn, mutation)
            if previous is not None:
                return previous
            get_assessment(conn, identifier)
            if residual_source(conn, identifier, digest, document_kind=kind):
                raise HTTPException(409, "Cette source appartient à un dossier supprimé ou dissocié. Le réimport identique est bloqué.")
            if records is not None:
                validate_import_against_purge(conn, identifier, records, kind)
            elif has_import_purge_guard(conn, identifier, kind):
                raise HTTPException(409, "Le périmètre de purge a changé. Réessayez pour vérifier ce fichier avant son import.")
            existing = conn.execute("SELECT id FROM source_file WHERE assessment_id=? AND kind=? AND digest=?",
                                    (identifier, kind, digest)).fetchone()
            if existing:
                raise HTTPException(409, "Ce fichier est déjà importé pour cette évaluation.")
            publish(store.blobs, staged)
            job = enqueue(conn, "import", identifier, {"digest": digest, "name": name, "document_kind": kind})
            mutation.record(conn, job["id"])
            return job


@router.post("/assessments/{identifier}/upload", status_code=202)
def upload_scan(request: Request, identifier: int, file: UploadFile = File(...), key: MutationKey = None):
    return enqueue_file(request.app.state.store, identifier, file, "scan", key)


@router.post("/assessments/{identifier}/documents", status_code=202)
def upload_reference(request: Request, identifier: int, file: UploadFile = File(...),
                     kind: Literal["subject", "reference", "rubric"] = Form(...), key: MutationKey = None):
    return enqueue_file(request.app.state.store, identifier, file, kind, key)


@router.get("/documents/{identifier}/original")
def original(request: Request, identifier: int):
    store = request.app.state.store
    with store.transaction() as conn:
        doc = one(conn, "SELECT name,digest FROM source_file WHERE id=?", (identifier,))
    return FileResponse(store.blobs / doc["digest"], media_type="application/octet-stream", filename=doc["name"])


@router.get("/pages/{identifier}/image")
def image(request: Request, identifier: int, thumbnail: bool = False, w: Literal["1600"] | None = None):
    store = request.app.state.store
    with store.transaction() as conn:
        page = page_record(conn, identifier)
    if thumbnail and w is not None:
        raise HTTPException(400, "Choisissez une taille de vignette.")
    digest = (page["thumbnail"] if thumbnail else None) or page["digest"]
    chemin = store.blobs / digest
    if chemin.is_symlink() or not chemin.is_file():
        raise HTTPException(404, "Image introuvable.")
    scan = charger_module("scan_image")
    tag = scan.etag_scan(digest, w is not None)
    headers = {"Cache-Control": scan.CACHE_PRIVE, "ETag": f'"{tag}"'}
    if parse_etags(request.headers.get("if-none-match")).contains_weak(tag):
        return Response(status_code=304, headers=headers)
    if w is None:
        return FileResponse(chemin, media_type="image/jpeg", headers=headers)
    try:
        contenu = scan.vignette_jpeg(chemin.read_bytes())
    except FileNotFoundError:
        raise HTTPException(404, "Image introuvable.") from None
    except (OSError, Image.DecompressionBombError):
        raise HTTPException(422, "Ce scan ne peut pas être affiché en vignette.") from None
    return Response(contenu, media_type="image/jpeg", headers=headers)


@router.patch("/pages/{identifier}")
def rotate(request: Request, identifier: int, payload: Rotate):
    with request.app.state.store.transaction(write=True) as conn:
        page = page_record(conn, identifier)
        if page["rotation"] != payload.expected_rotation:
            raise HTTPException(409, "La rotation a changé dans un autre onglet. Rechargez le scan.")
        if page["rotation"] != payload.rotation:
            conn.execute("UPDATE source_page SET rotation=? WHERE id=?", (payload.rotation, identifier))
            if page["copy_id"]:
                persist(conn, get_copy(conn, page["copy_id"]), "rotation d’affichage")
        return page_record(conn, identifier)


@router.post("/assessments/{identifier}/copies")
def new_copy(request: Request, identifier: int, payload: CopyInput, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["copy", identifier], payload.model_dump(), "copy")
    with request.app.state.store.transaction(write=True) as conn:
        previous = mutation.replay(conn)
        if previous is not None:
            return current(conn, previous, history=False)["copy"]
        copy = create_copy(conn, identifier, payload)
        mutation.record(conn, copy["id"])
        return copy


@router.get("/copies/{identifier}")
def get_submission(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        return current(conn, identifier)


@router.get("/copies/{identifier}/history/{version}")
def copy_history(request: Request, identifier: int, version: int):
    with request.app.state.store.transaction() as conn:
        row = one(conn, "SELECT * FROM copy_revision WHERE copy_id=? AND version=?", (identifier, version))
        return {**row, "data": load(row["data"])}


@router.post("/copies/{identifier}/history/{old_version}/restore")
def restore_reading(request: Request, identifier: int, old_version: int, payload: Version):
    with request.app.state.store.transaction(write=True) as conn:
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        old = load(one(conn, "SELECT data FROM copy_revision WHERE copy_id=? AND version=?",
                       (identifier, old_version))["data"])
        sampled = old.get("reading_acceptances", {})
        restored_regions = [{**item, "validated": False} if item["id"] in sampled else item for item in old["regions"]]
        values = {"version": payload.version, "feedback": old["feedback"], "regions": restored_regions,
                  "annotations": [{key: value for key, value in item.items() if key != "needs_review"}
                                  for item in old["annotations"]]}
        result = patch_copy(conn, identifier, CopyPatch.model_validate(values), author=request.app.state.review_actor)
        audit(conn, "restauration de lecture et annotations", identifier, {"restored_version": old_version})
        return result


@router.patch("/copies/{identifier}")
def update_submission(request: Request, identifier: int, payload: CopyPatch):
    with request.app.state.store.transaction(write=True) as conn:
        return patch_copy(conn, identifier, payload, author=request.app.state.review_actor)


class ConfirmedCopyPatch(CopyPatch):
    impact_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1500)


@router.post("/copies/{identifier}/retouches/impact")
def preview_submission_edit(request: Request, identifier: int, payload: CopyPatch):
    with request.app.state.store.transaction() as conn:
        preview = plan_copy_patch(conn, identifier, payload, request.app.state.review_actor)
        return describe_copy_patch(conn, identifier, payload, preview)


@router.post("/copies/{identifier}/retouches/confirmer")
def confirm_submission_edit(request: Request, identifier: int, payload: ConfirmedCopyPatch):
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(422, "Indiquez la raison de la retouche.")
    change = CopyPatch.model_validate(payload.model_dump(exclude_unset=True, exclude={"impact_token", "reason"}))
    with request.app.state.store.transaction(write=True) as conn:
        return patch_copy(conn, identifier, change, author=request.app.state.review_actor,
                          impact_token=payload.impact_token, reason=reason)


@router.post("/copies/{identifier}/pages/{page_id}/nouveau-scan")
def request_rescan(request: Request, identifier: int, page_id: int, payload: RescanRequest):
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(422, "Précisez le motif de la demande.")
    with request.app.state.store.transaction(write=True) as conn:
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        page = page_record(conn, page_id)
        if page["copy_id"] != identifier:
            raise HTTPException(422, "Cette page ne fait pas partie de la copie.")
        if any(item["page_id"] == page_id and item.get("status", "open") == "open" for item in copy["rescan_requests"]):
            raise HTTPException(409, "Une demande de nouveau scan est déjà ouverte pour cette page.")
        if len(copy["rescan_requests"]) >= 300:
            raise HTTPException(409, "Trop de demandes archivées pour cette copie.")
        author = request.app.state.review_actor
        copy["rescan_requests"].append({"page_id": page_id, "reason": reason, "author": author,
                                        "version": copy["version"] + 1, "date": now(), "status": "open"})
        persist(conn, copy, "demande d’un nouveau scan", invalidate_snapshot=False, author=author)
        return current(conn, identifier)


def rescan_source(conn, copy, page_id, request_version):
    entry = next((item for item in copy["rescan_requests"]
                  if item["page_id"] == page_id and item["version"] == request_version), None)
    if entry is None:
        raise HTTPException(404, "Demande de nouveau scan introuvable.")
    if entry.get("status", "open") != "open":
        raise HTTPException(409, "Cette demande de nouveau scan est déjà résolue.")
    source = page_record(conn, page_id)
    if source["copy_id"] != copy["id"]:
        raise HTTPException(409, "La page demandée a été déplacée. Rétablissez son emplacement pour la remplacer.")
    return source


def rescan_candidates(conn, copy, source, replacement_id=None):
    return all_rows(conn, """SELECT DISTINCT p.id,p.digest,p.number,f.name,f.id AS file_id,
                f.digest AS original_digest,j.id AS import_job_id
        FROM job j JOIN json_each(j.result,'$.page_ids') imported
        JOIN source_page p ON p.id=imported.value JOIN source_file f ON f.id=p.file_id
        WHERE j.kind='import' AND j.state IN ('succeeded','awaiting_review')
          AND j.target=? AND f.assessment_id=j.target AND f.kind='scan'
          AND json_extract(j.payload,'$.document_kind')='scan'
          AND json_extract(j.payload,'$.digest')=coalesce(f.container_digest,f.digest)
          AND EXISTS (SELECT 1 FROM json_each(j.result,'$.file_ids') WHERE value=f.id)
          AND p.digest<>? AND (? IS NULL OR p.id=?)
          AND NOT EXISTS (SELECT 1 FROM assignment a JOIN source_page assigned ON assigned.id=a.page_id
              JOIN source_file origin ON origin.id=assigned.file_id
              WHERE assigned.digest=p.digest AND origin.assessment_id=f.assessment_id)
          AND NOT EXISTS (SELECT 1 FROM copy_revision r JOIN submission s ON s.id=r.copy_id
              JOIN json_each(r.data,'$.pages') old ON json_extract(old.value,'$.id')=p.id
              WHERE s.assessment_id=f.assessment_id)
        ORDER BY j.id DESC,p.number,p.id""", (copy["assessment_id"], source["digest"], replacement_id, replacement_id))


@router.get("/copies/{identifier}/pages/{page_id}/nouveau-scan/{request_version}/candidats")
def list_rescan_candidates(request: Request, identifier: int, page_id: int, request_version: int):
    with request.app.state.store.transaction() as conn:
        copy = get_copy(conn, identifier)
        return {"pages": rescan_candidates(conn, copy, rescan_source(conn, copy, page_id, request_version))}


@router.post("/copies/{identifier}/pages/{page_id}/nouveau-scan/{request_version}/resoudre")
def resolve_rescan(request: Request, identifier: int, page_id: int, request_version: int, payload: RescanResolution):
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(422, "Précisez le motif du remplacement.")
    with request.app.state.store.transaction(write=True) as conn:
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        source = rescan_source(conn, copy, page_id, request_version)
        candidates = rescan_candidates(conn, copy, source, payload.replacement_page_id)
        if not candidates or candidates[0]["digest"] != payload.replacement_digest:
            raise HTTPException(409, "Cette page n’est plus disponible comme nouveau scan de l’évaluation. Actualisez les candidats.")
        replacement = candidates[0]
        pages = [PagePlacement(page_id=replacement["id"] if page["id"] == page_id else page["id"],
                               role=page["role"], printed_number=page["printed_number"], note=page["note"])
                 for page in page_records(conn, identifier)]
        assemble(conn, copy["assessment_id"], [CopyPlacement(copy_id=identifier, version=payload.version, pages=pages)], "")
        copy = get_copy(conn, identifier)
        author = request.app.state.review_actor
        resolution = {"replacement_page_id": replacement["id"], "import_job_id": replacement["import_job_id"],
                      "old_digest": source["digest"], "replacement_digest": replacement["digest"],
                      "replacement_file_id": replacement["file_id"], "original_digest": replacement["original_digest"],
                      "reason": reason, "date": now(), "author": author, "version": copy["version"] + 1}
        # Older copies may have several requests for one scan. All share its verified replacement.
        for entry in copy["rescan_requests"]:
            if entry["page_id"] == page_id and entry.get("status", "open") == "open":
                entry.update(status="resolved", resolution=resolution)
        persist(conn, copy, "résolution d’une demande de nouveau scan", invalidate_snapshot=False, author=author)
        return current(conn, identifier)


@router.post("/copies/{identifier}/decisions")
def decision(request: Request, identifier: int, payload: DecisionInput):
    with request.app.state.store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        return record_decision(conn, identifier, payload, author=request.app.state.review_actor)


@router.put("/copies/{identifier}/oral-evidence/{criterion_id}")
def oral_evidence(request: Request, identifier: int, criterion_id: str,
                  payload: OralEvidenceInput, key: MutationKey = None):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Enregistrez le constat depuis la session locale de l’Atelier.")
    mutation = Mutation.for_request(key, ["constat oral", identifier, criterion_id], payload.model_dump(mode="json"), "copy")
    with request.app.state.store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        if mutation.replay(conn) is not None:
            return current(conn, identifier)
        result = save_oral_evidence(conn, identifier, criterion_id, payload, author=request.app.state.review_actor)
        mutation.record(conn, identifier)
        return result


@router.post("/copies/{identifier}/history/{old_version}/decisions/{criterion_id}")
def restore_historical_decision(request: Request, identifier: int, old_version: int, criterion_id: str, payload: Version):
    with request.app.state.store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        return restore_decision(conn, identifier, old_version, criterion_id, payload.version,
                                author=request.app.state.review_actor)


@router.post("/copies/{identifier}/annotations/{annotation_id}/confirm")
def confirm_annotation_review(request: Request, identifier: int, annotation_id: str, payload: Version):
    with request.app.state.store.transaction(write=True) as conn:
        return confirm_annotation(conn, identifier, annotation_id, payload.version,
                                  author=request.app.state.review_actor)


@router.post("/copies/{identifier}/finalize")
def finalize_submission(request: Request, identifier: int, payload: Version):
    with request.app.state.store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        return finalize(conn, identifier, payload.version, author=request.app.state.review_actor)


@router.post("/assessments/{identifier}/finalize")
def finalize_batch(request: Request, identifier: int, payload: BatchValidate):
    completed, skipped = [], []
    with request.app.state.store.transaction(write=True) as conn:
        get_assessment(conn, identifier)
        assert_circuit_non_actif(conn, identifier)
        for copy_id, version in payload.versions.items():
            conn.execute("SAVEPOINT candidate")
            try:
                copy = get_copy(conn, copy_id)
                if copy["assessment_id"] != identifier:
                    raise HTTPException(422, "Copie d’une autre évaluation.")
                result = finalize(conn, copy_id, version, author=request.app.state.review_actor)
                completed.append({"copy_id": copy_id, "snapshot_id": result["id"]})
            except HTTPException as error:
                conn.execute("ROLLBACK TO candidate")
                skipped.append({"copy_id": copy_id, "reason": error.detail})
            finally:
                conn.execute("RELEASE candidate")
    return {"completed": completed, "skipped": skipped}


@router.get("/copies/{identifier}/feedback/draft")
def feedback_draft(request: Request, identifier: int, length: Literal["court", "standard"] = "standard",
                   tone: Literal["tu", "vous"] = "tu", detail: Literal["synthese", "preuves"] = "preuves",
                   density: Literal["aucune", "priorites", "detaillee"] = "priorites"):
    from .feedback import draft_feedback
    with request.app.state.store.transaction() as conn:
        body = current(conn, identifier, history=False)
    return draft_feedback(body["assessment"], body["copy"], length=length, tone=tone, detail=detail, density=density)


@router.get("/copies/{identifier}/masked/{page_id}")
def masked_preview(request: Request, identifier: int, page_id: int):
    store = request.app.state.store
    with store.transaction() as conn:
        copy = get_copy(conn, identifier)
        page = page_record(conn, page_id)
        if page["copy_id"] != identifier:
            raise HTTPException(404, "Page étrangère à la copie.")
        mask = next((mask for mask in copy["masks"] if mask["page_id"] == page_id), None)
        if mask is None:
            raise HTTPException(409, "Préparez le masque de la page avant l’aperçu.")
        if not mask["approved"] and not request.state.local_session:
            raise HTTPException(403, "Ouvrez une session locale pour voir le brouillon de masque.")
    try:
        return Response(masked_page((store.blobs / page["digest"]).read_bytes(), mask["boxes"]), media_type="image/jpeg")
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from None


def artifact_headers(digest):
    return {"X-Atelier-Artifact-ID": f"sha256:{digest}", "ETag": f'"sha256:{digest}"'}


def download(data, content_type, filename):
    content = data.encode("utf-8") if isinstance(data, str) else data
    return Response(content=content, media_type=content_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             **artifact_headers(hashlib.sha256(content).hexdigest())})


@router.get("/copies/{identifier}/export")
def export_copy(request: Request, identifier: int,
                mode: Literal["annotated", "dossier"] = "annotated", snapshot: int | None = None, provisional: bool = False):
    store = request.app.state.store
    with store.transaction() as conn:
        document = copy_document(conn, identifier, snapshot, provisional)
    return download(snapshot_pdf(document, store.blobs, mode), "application/pdf", f"copie-{identifier}-{document['id']}.pdf")


def assessment_snapshots(conn, identifier):
    assessment = get_assessment(conn, identifier)
    rows = snapshot_rows(conn, identifier)
    return assessment, [load(row["data"]) for row in rows]


ExportKey = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._-]{8,128}$",
                                 description="Même clé pour retrouver la préparation après une réponse perdue.")]


class ZipExportInput(Version):
    model_config = ConfigDict(extra="forbid")

    separator: Literal[";", ",", "\t"] = ";"
    decimal: Literal[",", "."] = ","


class PdfExportInput(Version):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["annotated", "dossier"] = "annotated"
    snapshot: int | None = Field(default=None, ge=1)
    provisional: bool = False


def export_session(request):
    if not request.state.local_session:
        raise HTTPException(403, "Ouvrez une session locale pour préparer ou télécharger cet export.")


@router.post("/assessments/{identifier}/exports/zip", status_code=202)
def enqueue_zip_export(request: Request, identifier: int, payload: ZipExportInput, key: ExportKey):
    """Prépare en arrière-plan le ZIP des résultats actuellement validés."""
    export_session(request)
    values = payload.model_dump()
    mutation = Mutation.for_request(key, [ZIP_JOB, identifier], values, "job")
    return request_export(request.app.state.store, ZIP_JOB, identifier, values, mutation)


@router.get("/assessments/{identifier}/exports/zip")
def latest_zip_export(request: Request, identifier: int, job_id: int | None = None):
    """Retrouve la dernière préparation après un rechargement de l’interface."""
    export_session(request)
    return export_status(request.app.state.store, ZIP_JOB, identifier, job_id)


@router.get("/assessments/{identifier}/exports/zip/{job_id}/download")
def download_zip_export(request: Request, identifier: int, job_id: int):
    """Télécharge uniquement un ZIP encore disponible et correspondant aux preuves courantes."""
    export_session(request)
    file, info, result = open_export(request.app.state.store, ZIP_JOB, identifier, job_id)
    return FileResponse(f"/proc/self/fd/{file.fileno()}", media_type="application/zip", stat_result=info,
                        filename=f"copies-{identifier}.zip", headers=artifact_headers(result["sha256"]),
                        background=BackgroundTask(file.close))


@router.post("/copies/{identifier}/exports/pdf", status_code=202)
def enqueue_pdf_export(request: Request, identifier: int, payload: PdfExportInput, key: ExportKey):
    """Prépare le PDF d’une copie, courante, provisoire ou historique."""
    export_session(request)
    values = payload.model_dump()
    mutation = Mutation.for_request(key, [PDF_JOB, identifier], values, "job")
    return request_export(request.app.state.store, PDF_JOB, identifier, values, mutation)


@router.get("/copies/{identifier}/exports/pdf")
def latest_pdf_export(request: Request, identifier: int, job_id: int | None = None):
    """Retrouve la dernière préparation ou une préparation précise après rechargement."""
    export_session(request)
    return export_status(request.app.state.store, PDF_JOB, identifier, job_id)


@router.get("/copies/{identifier}/exports/pdf/{job_id}/download")
def download_pdf_export(request: Request, identifier: int, job_id: int):
    """Télécharge le PDF tant que son contenu est compatible avec le registre et la version demandée."""
    export_session(request)
    file, info, result = open_export(request.app.state.store, PDF_JOB, identifier, job_id)
    return FileResponse(f"/proc/self/fd/{file.fileno()}", media_type="application/pdf", stat_result=info,
                        filename=result["filename"], headers=artifact_headers(result["sha256"]),
                        background=BackgroundTask(file.close))


@router.get("/assessments/{identifier}/export")
def export_assessment(request: Request, identifier: int, format: Literal["csv", "json", "zip"] = "csv",
                      separator: Literal[";", ",", "\t"] = ";", decimal: Literal[",", "."] = ","):
    store = request.app.state.store
    with store.transaction() as conn:
        assessment, snapshots = assessment_snapshots(conn, identifier)
    if format == "json":
        readable = [
            {**{key: value for key, value in item.items() if key != "pap_application_version"},
             "copy": {key: value for key, value in item["copy"].items() if key != "accommodations"}}
            if "pap_application_version" in item else item
            for item in snapshots
        ]
        return download(dump({"schema_version": "1.0", "assessment": assessment, "snapshots": readable}),
                        "application/json", f"releve-{identifier}.json")
    if format == "csv":
        return download(snapshot_csv(snapshots, separator, decimal), "text/csv; charset=utf-8", f"releve-{identifier}.csv")
    # Named temporary exports can survive a crashed process. An anonymous Linux
    # file supports streaming and byte ranges without leaving a student archive.
    temporary = tempfile.TemporaryFile(dir=store.tmp)
    try:
        digest = write_zip(temporary, snapshots, store.blobs, separator, decimal)
    except BaseException:
        temporary.close()
        raise
    return FileResponse(f"/proc/self/fd/{temporary.fileno()}", media_type="application/zip",
                        filename=f"copies-{identifier}.zip", headers=artifact_headers(digest),
                        background=BackgroundTask(temporary.close))
