"""Private intake and provenance for a published preparation handover."""

from hashlib import sha256
from os import fstat
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from . import prepared_manifest as manifest
from .copies import check_attribution, conditions_for, get_assessment
from .documents import DocumentError
from .idempotency import Mutation, MutationKey, replay_job
from .jobs import enqueue
from .store import all_rows, dump, load, one, require_version

router = APIRouter()


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    copy_id: manifest.Identifier
    student: int | None = Field(default=None, ge=1)
    duplicate_reason: str = Field(default="", max_length=1000)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: int = Field(ge=1)
    assessment: int = Field(ge=1)
    copies: list[Pick] = Field(min_length=1, max_length=100)


class Approved(Selection):
    token: manifest.Digest


def authorize(request, workspace, *, intake=True):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez la réception depuis la session locale de l’Atelier.")
    if intake:
        try:
            config = manifest.intake_settings(request.app.state.store)
        except DocumentError as error:
            raise HTTPException(409, str(error)) from None
        if config and workspace != config.workspace:
            raise HTTPException(403, "La remise est affectée à un autre espace de travail.")


def destination(conn, workspace, assessment):
    group = one(conn, """SELECT group_record.name,group_record.year FROM assessment a
        JOIN school_group group_record ON group_record.id=a.group_id
        WHERE a.id=? AND group_record.workspace_id=?""", (assessment, workspace),
        "Cette évaluation n’appartient pas à l’espace de réception.")
    return get_assessment(conn, assessment), group


def available(root, identifier):
    if root is None:
        raise HTTPException(409, "La zone de remise locale n’est pas configurée.")
    try:
        return manifest.load_lot(root.metadata, identifier, separated=root.separated)
    except DocumentError as error:
        raise HTTPException(409, str(error)) from None


def read_intake(request):
    try:
        return manifest.intake_paths(request.app.state.store)
    except DocumentError as error:
        raise HTTPException(409, str(error)) from None


def received(conn, workspace, lot):
    return {item["external_id"]: item for item in all_rows(conn, """SELECT external_id,copy_id,assessment_id
            FROM prepared_copy WHERE workspace_id=? AND namespace=? AND lot_id=?""",
                        (workspace, lot.espace_noms, lot.lot_id))}


def proposal(conn, root, identifier, payload):
    lot, digest, _ = available(root, identifier)
    evaluation, group = destination(conn, payload.workspace, payload.assessment)
    if group["year"] != lot.annee_scolaire:
        raise HTTPException(409, "L’année du lot et celle de l’évaluation ne concordent pas.")
    variant = lot.evaluation_proposee.get("variante")
    if variant and variant != evaluation["variant"]:
        raise HTTPException(409, "La variante proposée ne correspond pas à l’évaluation.")
    choices = {pick.copy_id: pick for pick in payload.copies}
    if len(choices) != len(payload.copies):
        raise HTTPException(422, "Une copie est sélectionnée deux fois.")
    latest = manifest.unique_by(lot.copies, "copy_id")
    known = received(conn, payload.workspace, lot)
    students = {}
    sources = set()
    for pick in payload.copies:
        copy = latest.get(pick.copy_id)
        if copy is None or copy.etat != "pret":
            raise HTTPException(409, "Une copie est inconnue ou encore à revoir dans la remise.")
        if pick.copy_id in known:
            raise HTTPException(409, "Une copie de cette remise est déjà enregistrée. Consultez son état avant de la modifier.")
        sources.update(page.source_id for page in (*copy.pages_ordonnees, *copy.zones_non_incluses))
        if pick.student is not None:
            current = conn.execute("SELECT condition_version FROM roster WHERE assessment_id=? AND student_id=?",
                                   (payload.assessment, pick.student)).fetchone()
            if (pick.student in students or current is None
                    or conn.execute("SELECT 1 FROM submission WHERE assessment_id=? AND student_id=? AND attempt=1",
                                    (payload.assessment, pick.student)).fetchone()):
                raise HTTPException(409, f"Copie {pick.copy_id} · L’identité est hors de la liste ou figure déjà dans la sélection ou l’évaluation.")
            effective = conditions_for(conn, payload.assessment, pick.student)
            try:
                check_attribution(evaluation, effective)
            except HTTPException as error:
                raise HTTPException(error.status_code, f"Copie {pick.copy_id} · {error.detail}") from None
            students[pick.student] = [current["condition_version"], effective.get("pap_application_version")]
    token = sha256(dump([root.stamp, digest, evaluation["version"], students, payload.model_dump()]).encode()).hexdigest()
    return {"token": token, "manifest_digest": digest, "roots_stamp": root.stamp, "assessment_version": evaluation["version"],
            "sources": len(sources), "copies": len(choices), "confirmed_identities": len(students),
            "pages": sum(latest[copy_id].nombre_pages for copy_id in choices), "group": group["name"],
            "group_proposal": lot.groupe_propose, "variant": evaluation["variant"], "assessment": evaluation["title"],
            "selections": [{"copy_id": pick.copy_id, "student": pick.student, "pages": latest[pick.copy_id].nombre_pages}
                           for pick in payload.copies]}


@router.get("/imports/prepared")
def list_delivery(request: Request, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    root = read_intake(request)
    if root is None:
        return {"configured": False, "lots": []}
    try:
        items = manifest.delivery(root.metadata).lots
    except DocumentError as error:
        raise HTTPException(409, str(error)) from None
    return {"configured": True, "lots": [{"id": item.lot_id, "version": item.version_manifeste} for item in items]}


@router.get("/imports/reception")
def delivery_overview(request: Request, workspace: int = Query(ge=1)):
    from .prepared_review import overview

    authorize(request, workspace)
    root = read_intake(request)
    with request.app.state.store.transaction() as conn:
        return overview(conn, root, workspace)


@router.get("/imports/prepared/{identifier}")
def lot_detail(request: Request, identifier: manifest.Identifier, workspace: int = Query(ge=1),
               assessment: int | None = Query(default=None, ge=1)):
    from .prepared_review import report_copies

    authorize(request, workspace)
    lot, digest, _ = available(read_intake(request), identifier)
    with request.app.state.store.transaction() as conn:
        known = received(conn, workspace, lot)
        copies = report_copies(conn, workspace, lot, known, assessment)
    return {"id": identifier, "digest": digest, "year": lot.annee_scolaire, "group": lot.groupe_propose,
            "evaluation": lot.evaluation_proposee, "version": lot.version_manifeste,
            "sources": [{"id": source.source_id, "pages": source.nombre_pages} for source in lot.sources],
            "copies": copies}


@router.post("/imports/prepared/{identifier}/preview")
def preview_delivery(request: Request, identifier: manifest.Identifier, payload: Selection):
    authorize(request, payload.workspace)
    with request.app.state.store.transaction() as conn:
        return proposal(conn, read_intake(request), identifier, payload)


@router.post("/imports/prepared/{identifier}", status_code=202)
def import_delivery(request: Request, identifier: manifest.Identifier, payload: Approved, key: MutationKey = None):
    authorize(request, payload.workspace)
    values = payload.model_dump()
    store = request.app.state.store
    mutation = Mutation.for_request(payload.token, ["prepared-delivery", identifier], values, "job")
    explicit = (Mutation.for_request(key, ["prepared-delivery", identifier], values, "job")
                if key and key != payload.token else mutation)
    with store.transaction(write=True) as conn:
        first = replay_job(conn, explicit) or replay_job(conn, mutation)
        if first is not None:
            if explicit != mutation and explicit.replay(conn) is None:
                explicit.record(conn, first["id"])
            return first
        selection = Selection.model_validate(payload.model_dump(exclude={"token"}))
        fresh = proposal(conn, read_intake(request), identifier, selection)
        if fresh["token"] != payload.token:
            raise HTTPException(409, "Le lot, l’évaluation ou les choix ont changé. Actualisez l’aperçu.")
        job = enqueue_delivery(conn, identifier, selection, fresh)
        mutation.record(conn, job["id"])
        if explicit != mutation:
            explicit.record(conn, job["id"])
        return job


def enqueue_delivery(conn, identifier, selection, fresh):
    active = conn.execute("""SELECT 1 FROM job WHERE kind='prepared_import'
            AND state IN ('queued','running','pausing','paused','cancelling')
            AND json_extract(payload,'$.lot')=? AND json_extract(payload,'$.workspace')=?""",
                          (identifier, selection.workspace)).fetchone()
    if active:
        raise HTTPException(409, "Un import de ce lot est déjà en cours. Retrouvez-le dans les traitements.")
    return enqueue(conn, "prepared_import", selection.assessment, {
        **selection.model_dump(), "lot": identifier, "manifest_digest": fresh["manifest_digest"],
        "assessment_version": fresh["assessment_version"], "preview_token": fresh["token"],
        "roots_stamp": fresh["roots_stamp"]})


@router.get("/imports/prepared/copies/{identifier}/provenance")
def provenance(request: Request, identifier: int, workspace: int = Query(ge=1)):
    authorize(request, workspace, intake=False)
    with request.app.state.store.transaction() as conn:
        one(conn, """SELECT copy.id FROM submission copy JOIN assessment a ON a.id=copy.assessment_id
                   JOIN school_group g ON g.id=a.group_id WHERE copy.id=? AND g.workspace_id=?""", (identifier, workspace))
        copy = one(conn, """SELECT id,lot_id,manifest_version,manifest_digest,derivative_version,validation,decisions
                           FROM prepared_copy WHERE workspace_id=? AND (copy_id=? OR id IN (
                               SELECT p.prepared_copy_id FROM prepared_page p JOIN assignment a ON a.page_id=p.page_id
                               WHERE a.copy_id=?)) ORDER BY copy_id=? DESC,id LIMIT 1""",
                   (workspace, identifier, identifier, identifier))
        pages = all_rows(conn, """SELECT page.page_id, page.source_number AS page_source,
                   page.derived_number AS page_derivee,page.geometry,original.id AS original,
                   original.source_id,original.digest AS sha256,original.private_name,original.lot_id,
                   CASE WHEN a.copy_id=? THEN a.position+1 END AS position
                   FROM prepared_page page JOIN prepared_origin original ON original.id=page.origin_id
                   LEFT JOIN assignment a ON a.page_id=page.page_id
                   WHERE page.prepared_copy_id=? OR a.copy_id=? ORDER BY position IS NULL,position,page.derived_number,page.page_id""",
                         (identifier, copy["id"], identifier))
    return {**copy, "validation": load(copy["validation"]), "decisions": load(copy["decisions"]),
            "pages": [{**page, "geometry": load(page["geometry"])} for page in pages]}


@router.get("/imports/prepared/originals/{identifier}")
def original_source(request: Request, identifier: int, workspace: int = Query(ge=1)):
    authorize(request, workspace, intake=False)
    store = request.app.state.store
    with store.transaction() as conn:
        document = one(conn, """SELECT f.digest,f.private_name FROM prepared_origin f
            JOIN assessment a ON a.id=f.assessment_id JOIN school_group g ON g.id=a.group_id
            WHERE f.id=? AND g.workspace_id=?""", (identifier, workspace))
    return FileResponse(store.blobs / document["digest"], media_type="application/pdf", filename=document["private_name"])


@router.get("/imports/prepared/{identifier}/copies/{external}/pdf")
def preview_prepared_pdf(request: Request, identifier: manifest.Identifier, external: manifest.Identifier,
                         workspace: int = Query(ge=1)):
    from .documents import limits

    authorize(request, workspace)
    root = read_intake(request)
    lot, _, base = available(root, identifier)
    asset = manifest.unique_by(lot.copies, "copy_id").get(external)
    if asset is None:
        raise HTTPException(404, "Cette copie ne figure pas dans le lot.")
    maximum = limits()["upload_bytes"]
    if asset.taille_octets > maximum:
        raise HTTPException(413, "Ce PDF dépasse la taille locale de prévisualisation.")
    return verified_preview(request, root, base, asset, "copie-preparee.pdf")


@router.get("/imports/prepared/{identifier}/sources/{source}/pdf")
def preview_published_source(request: Request, identifier: manifest.Identifier, source: manifest.Identifier,
                             workspace: int = Query(ge=1)):
    authorize(request, workspace)
    root = read_intake(request)
    lot, _, base = available(root, identifier)
    asset = manifest.unique_by(lot.sources, "source_id").get(source)
    if asset is None:
        raise HTTPException(404, "Cette source ne figure pas dans le lot.")
    return verified_preview(request, root, base, asset, "source-remise.pdf")


def verified_preview(request, root, base, asset, filename):
    # Serve the verified bytes, even if the publisher replaces the source during download.
    try:
        with TemporaryDirectory(prefix="apercu-remise-", dir=request.app.state.store.tmp) as directory:
            verified = manifest.validate_source_bytes(root.files, base, asset, Path(directory), lambda: None)
            stream = verified.open("rb")
    except DocumentError as error:
        raise HTTPException(409, str(error)) from None
    except OSError:
        raise HTTPException(409, "Impossible de préparer l’aperçu local du PDF.") from None
    return FileResponse(f"/proc/self/fd/{stream.fileno()}", media_type="application/pdf", filename=filename,
                        content_disposition_type="inline", stat_result=fstat(stream.fileno()),
                        background=BackgroundTask(stream.close))

