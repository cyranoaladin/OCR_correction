"""Restricted, same-origin PAP review and assessment conditions."""

from contextlib import asynccontextmanager
from datetime import date
import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

from . import pap, pap_jobs, pap_reassignment
from .documents import DocumentError
from .idempotency import Mutation, MutationKey
from .jobs import control
from .local_ocr import LocalOCRError, available as ocr_available, read_page
from .store import all_rows, load, now, one


@asynccontextmanager
async def lifespan(app):
    pap_jobs.recover_staging(app.state.store)
    yield


def teacher_session(request: Request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez les documents restreints depuis la session locale de l’Atelier.")


router = APIRouter(prefix="/pap/{workspace_id}", dependencies=[Depends(teacher_session)], lifespan=lifespan)


@router.get("/documents")
def list_documents(request: Request, workspace_id: int):
    with request.app.state.store.transaction() as conn:
        one(conn, "SELECT id FROM workspace WHERE id=?", (workspace_id,))
        return [pap.public_source(conn, row) for row in all_rows(conn, f"""SELECT {pap.SOURCE_COLUMNS}
            FROM pap_document WHERE workspace_id=? AND student_id IS NULL ORDER BY id DESC""", (workspace_id,))]


class DocumentUpload:
    def __init__(self, source: Annotated[UploadFile, File()],
                 kind: Annotated[pap.DocumentKind, Form()],
                 provenance: Annotated[str, Form(min_length=1, max_length=240)],
                 candidate: Annotated[int | None, Form(ge=1)] = None,
                 document_date: Annotated[date | None, Form()] = None,
                 review_date: Annotated[date | None, Form()] = None):
        self.raw = source.file.read(pap_jobs.MAX_SOURCE_BYTES + 1)
        self.details = pap_jobs.metadata(self.raw, source.filename, kind, provenance, candidate, document_date, review_date)


@router.post("/documents", status_code=201)
def upload_document(request: Request, workspace_id: int, payload: Annotated[DocumentUpload, Depends()],
                    key: MutationKey = None):
    store = request.app.state.store
    details = payload.details
    # Keep the idempotency fingerprint of the synchronous route.
    fields = ("kind", "digest", "name", "provenance", "candidate_id", "document_date", "review_date")
    mutation = Mutation.for_request(key, ["pap_document", workspace_id], [details[name] for name in fields], "pap_document")
    with store.transaction() as conn:
        previous = mutation.replay(conn)
        if previous is not None:
            return pap.public_source(conn, one(conn, f"SELECT {pap.SOURCE_COLUMNS} FROM pap_document WHERE id=?", (previous,)))
        pap_jobs.validate_scope(conn, workspace_id, details["candidate_id"])
    try:
        with pap_jobs.prepare_document(store, payload.raw) as (folder, prepared):
            with store.transaction(write=True) as conn:
                previous = mutation.replay(conn)
                if previous is not None:
                    return pap.public_source(conn, one(conn, f"SELECT {pap.SOURCE_COLUMNS} FROM pap_document WHERE id=?", (previous,)))
                identifier, reference = pap_jobs.insert_document(conn, workspace_id, payload.raw, details, folder, prepared)
                mutation.record(conn, identifier)
                return pap.public_source(conn, pap.source_by_reference(conn, workspace_id, reference))
    except DocumentError:
        raise HTTPException(422, "Le PDF n’a pas pu être préparé dans l’environnement local isolé.") from None


@router.post("/documents/prepare", status_code=202)
def prepare_document(request: Request, workspace_id: int, payload: Annotated[DocumentUpload, Depends()],
                     key: MutationKey = None):
    details = payload.details
    mutation = Mutation.for_request(key, ["pap_import", workspace_id], details, "pap_task")
    with request.app.state.store.transaction(write=True) as conn:
        identifier = mutation.replay(conn)
        if identifier is None:
            pap_jobs.validate_scope(conn, workspace_id, details["candidate_id"])
            identifier = pap_jobs.submitted_import(conn, workspace_id, details)
            if identifier is None:
                identifier = pap_jobs.enqueue_task(conn, workspace_id, "pap_import", details["candidate_id"],
                                                  raw=payload.raw, details=details)
            mutation.record(conn, identifier)
        return pap_jobs.present_task(conn, pap_jobs.task_by_job(conn, identifier))


@router.get("/tasks")
def private_tasks(request: Request, workspace_id: int, candidate: int | None = None):
    with request.app.state.store.transaction() as conn:
        pap_jobs.validate_scope(conn, workspace_id, candidate)
        rows = all_rows(conn, pap_jobs.TASK_SELECT + """ WHERE t.workspace_id=? AND
            t.candidate_id IS ? AND t.retired=0 AND j.kind='pap_import'
            ORDER BY t.job_id DESC LIMIT 50""", (workspace_id, candidate))
        return [pap_jobs.present_task(conn, row) for row in rows]


@router.get("/tasks/{reference}")
def private_task(request: Request, workspace_id: int, reference: str):
    with request.app.state.store.transaction() as conn:
        return pap_jobs.present_task(conn, pap_jobs.private_task(conn, workspace_id, reference), details=True)


class TaskControl(BaseModel):
    action: Literal["pause", "resume", "cancel"]


@router.post("/tasks/{reference}/control")
def control_private_task(request: Request, workspace_id: int, reference: str, payload: TaskControl, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_task_control", workspace_id, reference], payload.model_dump(), "pap_task")
    with request.app.state.store.transaction(write=True, secure_delete=True) as conn:
        identifier = mutation.replay(conn)
        task = pap_jobs.private_task(conn, workspace_id, reference)
        pap_jobs.present_task(conn, task)
        if identifier is None:
            control(conn, task["job_id"], payload.action)
            mutation.record(conn, task["job_id"])
        return pap_jobs.present_task(conn, pap_jobs.task_by_job(conn, task["job_id"]))


@router.get("/students/{student_id}")
def student_documents(request: Request, workspace_id: int, student_id: int):
    with request.app.state.store.transaction() as conn:
        pap.student_in_workspace(conn, workspace_id, student_id)
        sources = pap.sources_for(conn, workspace_id, student_id)
        return {"status": pap.basic_source_status(sources, pap.measures_for(conn, workspace_id, student_id)),
                "documents": [pap.public_source(conn, source) for source in sources]}


@router.get("/documents/{reference}")
def inspect_document(request: Request, workspace_id: int, reference: str):
    with request.app.state.store.transaction() as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        draft = one(conn, "SELECT text_draft FROM pap_document WHERE id=?", (source["internal_id"],))["text_draft"]
        return {"document": pap.public_source(conn, source), "text_draft": draft,
                "measures": pap.measure_history(conn, source["internal_id"]),
                "historical_uses": len(pap_reassignment.histories(conn, source["student_id"], reference))
                if source["student_id"] else 0}


@router.get("/documents/{reference}/original")
def original_document(request: Request, workspace_id: int, reference: str):
    with request.app.state.store.transaction() as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        raw = one(conn, "SELECT original FROM pap_document WHERE id=?", (source["internal_id"],))["original"]
    return Response(raw, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="document-prive.pdf"'})


@router.get("/documents/{reference}/pages/{number}")
def source_page(request: Request, workspace_id: int, reference: str, number: int):
    with request.app.state.store.transaction() as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        page = one(conn, "SELECT jpeg FROM pap_page WHERE document_id=? AND number=?", (source["internal_id"], number))
    return Response(page["jpeg"], media_type="image/jpeg")


@router.post("/documents/{reference}/pages/{number}/ocr")
def source_ocr(request: Request, workspace_id: int, reference: str, number: int):
    with request.app.state.store.transaction() as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        page = one(conn, "SELECT jpeg,width,height FROM pap_page WHERE document_id=? AND number=?",
                   (source["internal_id"], number))
    try:
        return {"regions": read_page(page["jpeg"], number, (page["width"], page["height"]), None)}
    except LocalOCRError:
        raise HTTPException(503, "OCR local indisponible. La page reste consultable pour une lecture humaine.") from None


@router.post("/documents/{reference}/pages/{number}/ocr/prepare", status_code=202)
def prepare_source_ocr(request: Request, workspace_id: int, reference: str, number: int, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_ocr", workspace_id, reference, number], {}, "pap_task")
    with request.app.state.store.transaction(write=True) as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        identifier = mutation.replay(conn)
        if identifier is None:
            if not ocr_available():
                raise HTTPException(503, "OCR local indisponible. La page reste consultable pour une lecture humaine.")
            one(conn, "SELECT number FROM pap_page WHERE document_id=? AND number=?", (source["internal_id"], number))
            active = conn.execute(pap_jobs.TASK_SELECT + """ WHERE t.document_id=? AND t.document_version=?
                AND t.page_number=? AND t.retired=0 AND j.kind='pap_ocr'
                AND j.state IN ('queued','running','pausing','paused') ORDER BY t.job_id DESC LIMIT 1""",
                (source["internal_id"], source["version"], number)).fetchone()
            if active:
                identifier = active["job_id"]
            else:
                candidate = source["student_id"] or source["candidate_id"]
                identifier = pap_jobs.enqueue_task(conn, workspace_id, "pap_ocr", candidate,
                                                  details={"page": number}, document=source)
            mutation.record(conn, identifier)
        return pap_jobs.present_task(conn, pap_jobs.task_by_job(conn, identifier))


@router.get("/documents/{reference}/pages/{number}/ocr/task")
def source_ocr_task(request: Request, workspace_id: int, reference: str, number: int):
    with request.app.state.store.transaction() as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        row = conn.execute(pap_jobs.TASK_SELECT + """ WHERE t.document_id=? AND t.document_version=?
            AND t.page_number=? AND t.retired=0 ORDER BY t.job_id DESC LIMIT 1""",
            (source["internal_id"], source["version"], number)).fetchone()
        return {"page": number, "version": source["version"],
                "task": pap_jobs.present_task(conn, dict(row), details=True) if row else None}


@router.put("/documents/{reference}/review")
def review_document(request: Request, workspace_id: int, reference: str, payload: pap.SourceReview,
                    key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_document_review", workspace_id, reference],
                                    payload.model_dump(), "pap_document")
    with request.app.state.store.transaction(write=True, secure_delete=True) as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        if mutation.replay(conn) is not None:
            return pap.public_source(conn, source)
        changed = pap.revise_source(conn, workspace_id, reference, payload, request.app.state.review_actor)
        mutation.record(conn, source["internal_id"])
        return changed


@router.post("/documents/{reference}/measures", status_code=201)
def add_measure(request: Request, workspace_id: int, reference: str, payload: pap.Measure, key: MutationKey = None):
    return store_measure(request, workspace_id, reference, payload, key)


def store_measure(request, workspace_id, reference, payload, key, measure=None):
    mutation = Mutation.for_request(key, ["pap_measure", workspace_id, reference, measure],
                                    payload.model_dump(mode="json"), "pap_measure")
    with request.app.state.store.transaction(write=True) as conn:
        source = pap.source_by_reference(conn, workspace_id, reference)
        identifier = mutation.replay(conn)
        if identifier is None:
            identifier = pap.revise_measure(conn, source, payload, request.app.state.review_actor, measure)
            mutation.record(conn, identifier)
        return pap.decode_measure(one(conn, "SELECT reference AS id,version,data,author,created_at FROM pap_measure WHERE id=?",
                                      (identifier,)))


@router.put("/documents/{reference}/measures/{measure}")
def change_measure(request: Request, workspace_id: int, reference: str, measure: str, payload: pap.MeasureRevision,
                   key: MutationKey = None):
    return store_measure(request, workspace_id, reference, payload, key, measure)


@router.get("/assessments/{assessment_id}/students/{student_id}")
def application(request: Request, workspace_id: int, assessment_id: int, student_id: int):
    with request.app.state.store.transaction() as conn:
        assessment = pap.scope(conn, workspace_id, assessment_id, student_id)
        sources = pap.sources_for(conn, workspace_id, student_id)
        saved = pap.latest_application(conn, assessment_id, student_id)
        measures = pap.measures_for(conn, workspace_id, student_id)
        available = []
        for situation in ("classroom", "official_exam"):
            available.extend(pap.available_measures(conn, workspace_id, student_id, assessment, situation))
        status = saved.get("status") or pap.basic_source_status(sources, measures)
        if status == "measure_confirmed":
            status = "measure_to_confirm"
        options = {row["id"]: row["version"] for row in available}
        return {"status": status, "student_id": student_id, "version": saved["version"], "variant": assessment["variant"],
                "measures": available, "saved": saved if saved["version"] else None,
                "criteria": [{"id": item["id"], "label": item["label"]} for item in assessment["rubric"] if item.get("pap_spelling")],
                "awaiting_actual": [item["measure_id"] for item in saved["items"] if item["actual"] == "unknown"],
                "needs_review": [item["measure_id"] for item in saved["items"]
                                 if options.get(item["measure_id"]) != item["measure_version"]]}


@router.post("/assessments/{assessment_id}/students/{student_id}/preview")
def preview_application(request: Request, workspace_id: int, assessment_id: int, student_id: int,
                        payload: pap.Application):
    with request.app.state.store.transaction() as conn:
        return pap.application_preview(conn, workspace_id, assessment_id, student_id, payload)


@router.post("/assessments/{assessment_id}/students/{student_id}/confirm")
def save_application(request: Request, workspace_id: int, assessment_id: int, student_id: int,
                     payload: pap.ConfirmedApplication, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_application", workspace_id, assessment_id, student_id],
                                    payload.model_dump(), "pap_application")
    with request.app.state.store.transaction(write=True) as conn:
        identifier = mutation.replay(conn)
        if identifier is None:
            identifier = pap.confirm_application(conn, workspace_id, assessment_id, student_id, payload,
                                                 request.app.state.review_actor)
            mutation.record(conn, identifier)
        saved = one(conn, "SELECT version,data,author,created_at FROM pap_application WHERE id=?", (identifier,))
        data = load(saved.pop("data"))
        return {**saved, **data}


@router.get("/assessments/{assessment_id}/practical-group")
def practical_situations(request: Request, workspace_id: int, assessment_id: int):
    with request.app.state.store.transaction() as conn:
        one(conn, "SELECT a.id FROM assessment a JOIN school_group g ON g.id=a.group_id WHERE a.id=? AND g.workspace_id=?",
            (assessment_id, workspace_id))
        students = all_rows(conn, "SELECT student_id FROM roster WHERE assessment_id=? ORDER BY student_id", (assessment_id,))
        situations = []
        for student in students:
            student_id = student["student_id"]
            saved = pap.latest_application(conn, assessment_id, student_id)
            record = {"student_id": student_id, "version": saved["version"], "eligible": False,
                      "reason": "Confirmation individuelle requise."}
            candidate = pap.practical_application(saved)
            if candidate is not None:
                try:
                    draft = pap.application_preview(conn, workspace_id, assessment_id, student_id, candidate)
                    if not draft["affected_criteria"] and not draft["application"]["conflicts"]:
                        record.update(eligible=True, reason="")
                except HTTPException:
                    record["reason"] = "La portée ou la version d’une mesure doit être revue."
            situations.append(record)
        return {"situations": situations}


@router.post("/assessments/{assessment_id}/practical-group/preview")
def practical_preview(request: Request, workspace_id: int, assessment_id: int, payload: pap.PracticalGroup):
    with request.app.state.store.transaction() as conn:
        token, scopes = pap.practical_group_preview(conn, workspace_id, assessment_id, payload)
        return {"token": token, "situations": [{"student_id": student, "version": candidate.version}
                                                for student, candidate, _ in scopes]}


@router.post("/assessments/{assessment_id}/practical-group/confirm")
def practical_confirmation(request: Request, workspace_id: int, assessment_id: int, payload: pap.ConfirmedGroup,
                            key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_group", workspace_id, assessment_id], payload.model_dump(), "pap_group")
    with request.app.state.store.transaction(write=True) as conn:
        if mutation.replay(conn) is None:
            token, scopes = pap.practical_group_preview(conn, workspace_id, assessment_id, payload)
            if not hmac.compare_digest(token, payload.token):
                raise HTTPException(409, "Une situation a changé. Préparez une nouvelle confirmation groupée.")
            identifiers = [pap.confirm_application(conn, workspace_id, assessment_id, student_id,
                           pap.ConfirmedApplication(token=stamp, **candidate.model_dump()), request.app.state.review_actor)
                           for student_id, candidate, stamp in scopes]
            mutation.record(conn, len(identifiers))
            if mutation.key is not None:
                conn.executemany("INSERT INTO pap_group_receipt VALUES(?,?,?)",
                                 [(mutation.key, position, identifier) for position, identifier in enumerate(identifiers)])
        else:
            identifiers = [item["application_id"] for item in all_rows(conn, """SELECT application_id
                           FROM pap_group_receipt WHERE key_hash=? ORDER BY position""", (mutation.key,))]
            if any(identifier is None for identifier in identifiers):
                raise HTTPException(410, "Une application de cette confirmation groupée a été supprimée.")
        return {"situations": [one(conn, "SELECT student_id,version FROM pap_application WHERE id=?", (identifier,))
                                for identifier in identifiers]}


@router.post("/documents/{reference}/reassignment/preview")
def preview_reassignment(request: Request, workspace_id: int, reference: str, payload: pap_reassignment.Reassignment):
    with request.app.state.store.transaction() as conn:
        return pap_reassignment.preview(conn, workspace_id, reference, payload)[2]


@router.post("/documents/{reference}/reassignment/confirm")
def confirm_reassignment(request: Request, workspace_id: int, reference: str,
                         payload: pap_reassignment.ReassignmentConfirmation, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["pap_dissociation", workspace_id, reference], payload.model_dump(), "pap_dissociation")
    with request.app.state.store.transaction(write=True, secure_delete=True) as conn:
        identifier = mutation.replay(conn)
        if identifier is None:
            identifier = pap_reassignment.confirm(conn, workspace_id, reference, payload, request.app.state.review_actor)
            mutation.record(conn, identifier)
        return pap_reassignment.current_receipt(conn, workspace_id, identifier)


@router.get("/assessments/{assessment_id}/students/{student_id}/history")
def pap_application_history(request: Request, workspace_id: int, assessment_id: int, student_id: int):
    with request.app.state.store.transaction() as conn:
        return pap_reassignment.application_history(conn, workspace_id, assessment_id, student_id)
