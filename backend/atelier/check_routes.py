import hashlib
from difflib import unified_diff

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .copies import get_copy, page_record
from .grading import IDENTIFIER, validated_code
from .idempotency import Mutation, MutationKey, replay_job
from .jobs import enqueue
from .sandbox import OUTPUT_LIMIT, isolation_available
from .store import all_rows, load, one, require_version

router = APIRouter()


class PythonInput(BaseModel):
    version: int
    region_id: str
    cases: list[dict] = Field(min_length=1, max_length=20)
    repair: str | None = Field(default=None, min_length=1, max_length=50_000)


class MathInput(BaseModel):
    version: int
    left: str = Field(min_length=1, max_length=400)
    right: str = Field(min_length=1, max_length=400)
    assumptions: dict[str, str] = Field(default_factory=dict, max_length=1)


def require_isolation():
    if not isolation_available():
        raise HTTPException(503, "Isolement indisponible sur ce poste. Analyse statique uniquement.")


@router.post("/copies/{identifier}/checks/python", status_code=202)
def python_check(request: Request, identifier: int, payload: PythonInput, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["python-check", identifier], payload.model_dump(), "job")
    with request.app.state.store.transaction(write=True) as conn:
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        require_isolation()
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        code = validated_code(copy, payload.region_id)
        if not code:
            raise HTTPException(409, "Validez une région Python lisible avant de l’exécuter.")
        region = next(item for item in copy["regions"] if item["id"] == payload.region_id)
        page = page_record(conn, region["page_id"])
        entry = {"code": code, "cases": payload.cases, "copy_version": payload.version, "region_id": payload.region_id,
                 "reading_sha256": code_digest(code),
                 "source": {"page_id": page["id"], "original_sha256": page["original_digest"]}}
        if payload.repair is not None:
            if (payload.repair == code or not payload.repair.strip()
                    or len(payload.repair.encode("utf-8")) > OUTPUT_LIMIT or "\0" in payload.repair):
                raise HTTPException(422, "Saisissez une réparation distincte, non vide et dans la limite du code exécutable.")
            entry["repair"] = payload.repair
        job = enqueue(conn, "python_check", identifier, entry)
        mutation.record(conn, job["id"])
        return job


def code_digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@router.get("/copies/{identifier}/checks/python/history")
def python_history(request: Request, identifier: int, region_id: str = Query(pattern=IDENTIFIER)):
    with request.app.state.store.transaction() as conn:
        get_copy(conn, identifier)
        return all_rows(conn, """SELECT id AS job_id, state, created_at,
            CASE WHEN json_type(payload,'$.repair')='text' THEN 'repair' ELSE 'reading' END AS code_role
            FROM job WHERE kind='python_check' AND target=? AND json_extract(payload,'$.region_id')=?
            ORDER BY id DESC LIMIT 50""", (identifier, region_id))


@router.get("/copies/{identifier}/checks/python/history/{job_id}")
def python_history_entry(request: Request, identifier: int, job_id: int):
    with request.app.state.store.transaction() as conn:
        row = one(conn, "SELECT payload FROM job WHERE id=? AND target=? AND kind='python_check'",
                  (job_id, identifier), "Vérification Python inconnue dans cette copie.")
    entry = load(row["payload"])
    reading, repair = entry["code"], entry.get("repair")
    lines = []
    if repair is not None:
        for line in unified_diff(reading.splitlines(keepends=True), repair.splitlines(keepends=True),
                                 fromfile="Transcription validée", tofile="Proposition réparée"):
            lines.append(line if line.endswith("\n") else line + "\n\\ Fin de ligne absente\n")
    return {"job_id": job_id, "reading": reading, "repair": repair, "diff": "".join(lines), "source": entry.get("source"),
            "copy_version": entry["copy_version"], "region_id": entry["region_id"],
            "reading_sha256": entry.get("reading_sha256") or code_digest(reading),
            "repair_sha256": code_digest(repair) if repair is not None else None}


@router.post("/copies/{identifier}/checks/math", status_code=202)
def math_check(request: Request, identifier: int, payload: MathInput, key: MutationKey = None):
    values = payload.model_dump()
    mutation = Mutation.for_request(key, ["math-check", identifier], values, "job")
    with request.app.state.store.transaction(write=True) as conn:
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        require_isolation()
        require_version(get_copy(conn, identifier), payload.version)
        job = enqueue(conn, "math_check", identifier, values)
        mutation.record(conn, job["id"])
        return job
