import os
import re
import secrets
import sqlite3
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError

from .api_qualification import router as api_qualification_api
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .archive_retention import archive_catalog
from .assessment_routes import router as assessments
from .backup_routes import router as backups_api
from .calibration import router as calibration
from .check_routes import router as checks
from .circuit_preparation import router as circuit_preparation
from .circuit_resultats import router as circuit_resultats
from .circuit_verification import router as circuit_verification
from .circuit_runtime import charger_module
from .circuit_web import monter_circuit
from .demo import router as demo
from .documents import limits
from .idempotency import Mutation, MutationKey
from .identity_routes import router as identity_api
from .operations import router as operations
from .pap_routes import router as pap_api
from .prepared_lists import router as prepared_lists_api
from .prepared_routes import router as prepared_api
from .prepared_review import router as prepared_review_api
from .privacy import router as privacy
from .reading_policy import checkpoint_on_startup as checkpoint_reading_policies
from .reading_policy_routes import router as reading_policy_api
from .remediation import router as remediation
from .reports import router as reports
from .school import CsvInput, GroupInput, csv_preview, group, import_csv
from .purge_registry import RegistryError
from .release import VERSION
from .store import Store, all_rows, location, one
from .student_summaries import router as student_summaries
from .variant_routes import router as variant_api

api = APIRouter(prefix="/api/v1")
ROUTES_SCANS = re.compile(r"/(?:api/v1/pages/[0-9]+/image|circuit/[0-9]+/page/[^/]+/[^/]+)")


class WorkspaceInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@api.get("/state")
def state(request: Request, workspace: int = 1):
    with request.app.state.store.transaction() as conn:
        return {
            "workspaces": all_rows(conn, "SELECT * FROM workspace ORDER BY id"),
            "groups": all_rows(conn, "SELECT * FROM school_group WHERE workspace_id=? ORDER BY year DESC,name",
                               (workspace,)),
            "students": all_rows(conn, """SELECT s.*,
                (SELECT group_concat(e.group_id) FROM enrollment e WHERE e.student_id=s.id) AS groups
                FROM student s WHERE workspace_id=? ORDER BY id""", (workspace,)),
            "assessments": all_rows(conn, """SELECT a.id,a.title,a.date,a.profile,a.group_id,a.version,a.variant,
                json_extract(ar.data,'$.session') AS session,
                (SELECT count(*) FROM submission s WHERE s.assessment_id=a.id) AS copy_count
                FROM assessment a JOIN school_group g ON a.group_id=g.id
                LEFT JOIN assessment_revision ar ON ar.assessment_id=a.id AND ar.version=a.version
                WHERE g.workspace_id=?
                ORDER BY a.date DESC,a.id DESC""", (workspace,)),
            "jobs": all_rows(conn, """SELECT id, kind, state, error, created_at FROM job
                WHERE state IN ('queued','running','paused','outcome_unknown')
                    AND kind NOT IN ('pap_import','pap_ocr','circuit_verify_blind','circuit_verify_qualification')
                ORDER BY id DESC LIMIT 15"""),
        }


@api.post("/workspaces")
def create_workspace(request: Request, payload: WorkspaceInput, key: MutationKey = None):
    mutation = Mutation.for_request(key, "workspaces", payload.model_dump(), "workspace")
    with request.app.state.store.transaction(write=True) as conn:
        previous = mutation.replay(conn)
        if previous is not None:
            return one(conn, "SELECT * FROM workspace WHERE id=?", (previous,))
        workspace = one(conn, "INSERT INTO workspace(name) VALUES (?) RETURNING *", (payload.name.strip(),))
        mutation.record(conn, workspace["id"])
        return workspace


@api.post("/groups")
def create_group(request: Request, payload: GroupInput):
    with request.app.state.store.transaction(write=True) as conn:
        one(conn, "SELECT id FROM workspace WHERE id=?", (payload.workspace,))
        return group(conn, payload.workspace, payload.year, payload.name)


@api.post("/students/preview")
def preview(request: Request, payload: CsvInput):
    with request.app.state.store.transaction() as conn:
        return csv_preview(conn, payload)


@api.post("/students/import")
def students_import(request: Request, payload: CsvInput, key: MutationKey = None):
    if key is None and 0 in payload.identities.values():
        raise HTTPException(428, "Utilisez une clé d’idempotence pour confirmer la création d’une identité sans identifiant institutionnel.")
    mutation = Mutation.for_request(key, "students/import", payload.model_dump(), "student_list")
    with request.app.state.store.transaction(write=True) as conn:
        previous = mutation.replay(conn)
        if previous is not None:
            return {"imported_count": previous, "replayed": True}
        result = import_csv(conn, payload)
        mutation.record(conn, len(result["rows"]))
        return result


@api.get("/backups", summary="Consulter les archives chiffrées indexées pour l’installation")
def backups(request: Request):
    try:
        return {"archives": archive_catalog(request.app.state.store)}
    except RegistryError as error:
        raise HTTPException(409, str(error)) from None


def create_app(root=None):
    app = FastAPI(title="Atelier de correction", version=VERSION, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.state.review_actor = "agent_recette" if os.environ.get("ATELIER_REVIEW_ACTOR") == "agent_recette" else "session_locale"
    app.state.store = Store(root or location())
    app.state.store.init()
    checkpoint_reading_policies(app.state.store)
    port = int(os.environ.get("ATELIER_PORT", "8765"))
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    session = secrets.token_urlsafe(32)
    session_cookie = f"atelier_local_{port}"
    max_upload = limits()["upload_bytes"] + 128 * 1024

    @app.middleware("http")
    async def local_origin(request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if host not in hosts or (origin and origin != f"http://{host}"):
            return JSONResponse({"detail": "Origine locale requise."}, 403)
        browser_session = secrets.compare_digest(request.cookies.get(session_cookie, "").encode(), session.encode())
        request.state.local_session = browser_session
        poste = request.url.path.startswith("/circuit/")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if (poste and not browser_session) or (not poste and (request.headers.get("x-atelier") != "1" or (origin and not browser_session))):
                return JSONResponse({"detail": "Session locale requise. Rechargez la page avant d’enregistrer."}, 403)
            raw_length = request.headers.get("content-length", "0")
            if not raw_length.isascii() or not raw_length.isdigit() or len(raw_length) > 10:
                return JSONResponse({"detail": "Taille de requête invalide."}, 413)
            if request.headers.get("transfer-encoding") or int(raw_length) > (64 * 1024 if poste else max_upload):
                return JSONResponse({"detail": "La requête dépasse la limite d’import."}, 413)
        response = await call_next(request)
        if request.method == "GET" and not browser_session:
            response.set_cookie(session_cookie, session, httponly=True, samesite="strict")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin" if poste else "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        cache_scan = (response.status_code in (200, 206, 304) and ROUTES_SCANS.fullmatch(request.url.path)
                      and response.headers.get("Cache-Control") == charger_module("scan_image").CACHE_PRIVE)
        if (request.url.path.startswith("/api") or poste) and not cache_scan:
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("Content-Security-Policy", (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self' data:; worker-src 'self' blob:; frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
        ))
        return response

    @app.exception_handler(RequestValidationError)
    def validation_error(_request, error):
        return JSONResponse({"detail": [{"loc": entry["loc"], "msg": "Valeur ou format invalide."}
                                        for entry in error.errors()]}, 422)

    @app.exception_handler(sqlite3.IntegrityError)
    def conflict(_request, _error):
        return JSONResponse({"detail": "Une donnée existe déjà ou l’association est incompatible. Rechargez et vérifiez."}, 409)

    @app.exception_handler(sqlite3.OperationalError)
    def database_error(_request, _error):
        return JSONResponse({"detail": "La base est occupée ou le disque est indisponible. Vérifiez l’espace et réessayez."}, 503)

    @app.exception_handler(OSError)
    def filesystem_error(_request, _error):
        return JSONResponse({"detail": "L’écriture a échoué. Vérifiez l’espace disque et les droits du dossier de données."}, 507)

    app.include_router(api)
    for router in (assessments, operations, reports, demo, checks, variant_api, identity_api, privacy, calibration, remediation, backups_api, prepared_api, prepared_review_api, prepared_lists_api, pap_api, reading_policy_api, api_qualification_api, student_summaries, circuit_preparation, circuit_verification, circuit_resultats):
        app.include_router(router, prefix="/api/v1")
    monter_circuit(app, port)
    directory = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if directory.is_dir():
        app.mount("/", StaticFiles(directory=directory, html=True), name="atelier")
    return app
