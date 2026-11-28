"""Suggestions locales d’identité pour la revue du masquage d’une copie."""

from hashlib import sha256

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .assembly import words
from .copies import CopyPatch, get_copy, page_record, patch_copy
from .documents import DocumentError, PreparationInterrupted, limits, transformed_box
from .idempotency import Mutation, MutationKey, replay_job
from .image_variants import prepare_variant
from .jobs import enqueue, job_public, transition
from .local_ocr import LocalOCRError, read_page
from .store import all_rows, dump, load, one, require_version

router = APIRouter()


class IdentityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


def context(conn, copy_id, page_id, version=None):
    copy = get_copy(conn, copy_id)
    if version is not None:
        require_version(copy, version)
    page = page_record(conn, page_id)
    if page["copy_id"] != copy_id:
        raise HTTPException(404, "Cette page ne fait pas partie de la copie.")
    roster = all_rows(conn, "SELECT student_id,identity FROM roster WHERE assessment_id=? ORDER BY student_id",
                      (copy["assessment_id"],))
    return copy, page, roster


def page_signature(page):
    return tuple(page[key] for key in ("id", "file_id", "digest", "original_digest", "width", "height", "rotation"))


def contains(text, sequence):
    return bool(sequence) and any(text[offset:offset + len(sequence)] == sequence
                                  for offset in range(len(text) - len(sequence) + 1))


def proposals(regions, roster, rotation):
    references = []
    for row in roster:
        identity = load(row["identity"])
        code = words(identity["student_id"])
        first, last = words(identity["prenom"]), words(identity["nom"])
        codes = [code] if len("".join(code)) >= 3 else []
        names = [first + last, last + first] if first and last else []
        references.append((row["student_id"], codes + names))
    matches = []
    for region in regions:
        if region["box"][1] >= 1 / 3:
            continue
        line = words(region["text"])
        candidates = [identifier for identifier, keys in references if any(contains(line, key) for key in keys)]
        if candidates:
            box = transformed_box(region["box"], -rotation % 360)
            matches.append({"box": list(box), "candidate_ids": candidates})
    return matches


def covers(outer, inner):
    x, y, w, h = outer
    px, py, pw, ph = inner
    return x <= px and y <= py and px + pw <= x + w and py + ph <= y + h


@router.post("/copies/{identifier}/pages/{page_id}/identity-proposals", deprecated=True)
def detect_identity(request: Request, identifier: int, page_id: int, payload: IdentityInput):
    return prepare_identity(request.app.state.store, identifier, page_id, payload.version, request.app.state.review_actor)


def identity_basis(page, roster):
    return sha256(dump([page_signature(page), roster]).encode()).hexdigest()


def prepare_identity(store, identifier, page_id, version, author, *, job=None, basis=None):
    with store.transaction() as conn:
        _, page, roster = context(conn, identifier, page_id, version)
        if basis is not None and identity_basis(page, roster) != basis:
            raise HTTPException(409, "La source ou la liste d’élèves a changé. Relancez la détection.")
    try:
        maximum = limits()["upload_bytes"]
        with (store.blobs / page["digest"]).open("rb") as source:
            raw = source.read(maximum + 1)
    except OSError:
        raise HTTPException(409, "La page source est indisponible.") from None
    if len(raw) > maximum or sha256(raw).hexdigest() != page["digest"]:
        raise HTTPException(409, "La page source a changé. Rechargez la copie.")
    rotation = page["rotation"]
    try:
        dimensions = page["width"], page["height"]
        if rotation:
            rotated = prepare_variant(raw, rotation=rotation)
            raw, dimensions = rotated["jpeg"], (rotated["width"], rotated["height"])
        matches = proposals(read_page(raw, page_id, dimensions, None), roster, rotation)
    except (DocumentError, LocalOCRError):
        raise HTTPException(422, "La lecture locale de l’en-tête a échoué. Vérifiez la page et le moteur OCR local.") from None
    with store.transaction(write=True) as conn:
        if job and not conn.execute("SELECT 1 FROM job WHERE id=? AND state='running' AND attempt=?",
                                    (job["id"], job["attempt"])).fetchone():
            raise PreparationInterrupted()
        copy, latest, latest_roster = context(conn, identifier, page_id, version)
        if page_signature(page) != page_signature(latest) or roster != latest_roster:
            raise HTTPException(409, "La source ou la liste d’élèves a changé. Relancez la détection.")
        existing = next((mask for mask in copy["masks"] if mask["page_id"] == page_id), None)
        boxes = list(existing["boxes"]) if existing else []
        before = len(boxes)
        for match in matches:
            if not any(covers(box, match["box"]) for box in boxes):
                boxes.append(match["box"])
        added = len(boxes) - before
        if added:
            if len(boxes) > 100:
                raise HTTPException(409, "Réduisez le nombre de masques avant d’ajouter les rectangles proposés.")
            updated = {"page_id": page_id, "boxes": boxes, "approved": False}
            masks = [updated if item["page_id"] == page_id else item for item in copy["masks"]] if existing else [*copy["masks"], updated]
            patch_copy(conn, identifier, CopyPatch(version=version, masks=masks), author=author)
        candidates = sorted({item for match in matches for item in match["candidate_ids"]})
        result = {"candidate_ids": candidates, "multiple": len(candidates) > 1, "regions": matches, "added_masks": added}
        if job:
            transition(conn, job["id"], "succeeded", result=result)
        return result


def session_required(request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"same-site", "cross-site"}:
        raise HTTPException(403, "Ouvrez la revue de l’identité depuis l’Atelier local.")


class IdentityJobInput(IdentityInput):
    workspace: int = Field(ge=1)


def require_workspace(conn, copy_id, workspace):
    one(conn, """SELECT s.id FROM submission s JOIN assessment a ON a.id=s.assessment_id
                 JOIN school_group g ON g.id=a.group_id WHERE s.id=? AND g.workspace_id=?""",
        (copy_id, workspace), "Cette copie n’appartient pas à l’espace sélectionné.")


@router.post("/copies/{identifier}/pages/{page_id}/identity-proposals/jobs", status_code=202)
def start_identity_job(request: Request, identifier: int, page_id: int, payload: IdentityJobInput, key: MutationKey = None):
    session_required(request)
    store = request.app.state.store
    mutation = Mutation.for_request(key, ["identity-proposals", identifier, page_id], payload.model_dump(), "job")
    with store.transaction(write=True) as conn:
        require_workspace(conn, identifier, payload.workspace)
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        _, page, roster = context(conn, identifier, page_id, payload.version)
        basis = identity_basis(page, roster)
        active = conn.execute("""SELECT * FROM job WHERE kind='identity_detect' AND target=?
            AND state IN ('queued','running','pausing','paused')
            AND json_extract(payload,'$.page_id')=? AND json_extract(payload,'$.version')=?
            AND json_extract(payload,'$.basis')=? ORDER BY id DESC LIMIT 1""",
            (identifier, page_id, payload.version, basis)).fetchone()
        result = job_public(active) if active else enqueue(conn, "identity_detect", identifier,
            {"page_id": page_id, "version": payload.version, "author": request.app.state.review_actor, "basis": basis})
        mutation.record(conn, result["id"])
        return result


def private_result(job):
    return {**job_public(job), "result": load(job["result"]) if job["result"] else None}


@router.get("/copies/{identifier}/pages/{page_id}/identity-proposals/jobs/latest")
def latest_identity_job(request: Request, identifier: int, page_id: int, workspace: int = Query(ge=1)):
    session_required(request)
    with request.app.state.store.transaction() as conn:
        require_workspace(conn, identifier, workspace)
        job = conn.execute("""SELECT * FROM job WHERE kind='identity_detect' AND target=?
            AND json_extract(payload,'$.page_id')=? ORDER BY id DESC LIMIT 1""", (identifier, page_id)).fetchone()
        _, page, roster = context(conn, identifier, page_id)
        if job and load(job["payload"])["basis"] == identity_basis(page, roster):
            return private_result(job)
        return None


@router.get("/copies/{identifier}/pages/{page_id}/identity-proposals/jobs/{job_id}")
def identity_job_result(request: Request, identifier: int, page_id: int, job_id: int, workspace: int = Query(ge=1)):
    session_required(request)
    with request.app.state.store.transaction() as conn:
        require_workspace(conn, identifier, workspace)
        if page_record(conn, page_id)["copy_id"] != identifier:
            raise HTTPException(404, "Cette page ne fait pas partie de la copie.")
        job = one(conn, """SELECT * FROM job WHERE id=? AND kind='identity_detect' AND target=?
                  AND json_extract(payload,'$.page_id')=?""", (job_id, identifier, page_id))
        return private_result(job)
