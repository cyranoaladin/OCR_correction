"""Published rosters, reviewed on the verified file within the local workspace."""

from hashlib import sha256
import json
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import ConfigDict, Field, ValidationError

from . import prepared_manifest as manifest
from .documents import DocumentError
from .prepared_routes import authorize, read_intake
from .school import CsvInput, csv_preview, import_csv
from .store import dump, load, now

router = APIRouter()
MAX_LIST_BYTES = 1_000_000


class PublishedOptions(CsvInput):
    model_config = ConfigDict(extra="forbid")
    csv: Literal[None] = None
    workspace: int = Field(ge=1)
    role: Literal["roster"] = "roster"
    sha256: manifest.Digest
    encoding: Literal["utf-8", "windows-1252"] = "utf-8"


class Confirmation(PublishedOptions):
    token: manifest.Digest


def ready_lists(root):
    if root is None:
        return None, {}
    try:
        index = manifest.delivery(root.metadata)
        return index, manifest.unique_by(index.referentiels, "roster_id")
    except DocumentError as error:
        raise HTTPException(409, str(error)) from None


def read_roster(root, identifier, expected=None):
    index, entries = ready_lists(root)
    asset = entries.get(identifier)
    if asset is None:
        raise HTTPException(404, "Cette liste ne figure pas dans la remise.")
    if expected is not None and expected != asset.sha256:
        raise HTTPException(409, "Cette version de la liste a changé. Rouvrez la liste publiée.")
    location = PurePosixPath(asset.chemin_relatif)
    allowed_folders = {".", "output/csv_nettoyes"} if root.separated else {"referentiels/listes_groupes"}
    if (location.parent.as_posix() not in allowed_folders or location.is_absolute() or ".." in location.parts
            or location.as_posix() != asset.chemin_relatif or location.suffix.lower() != ".csv"
            or asset.taille_octets > MAX_LIST_BYTES):
        raise HTTPException(409, "L’emplacement ou la taille de la liste est hors périmètre.")
    try:
        with manifest.private_file(root.files, location.as_posix()) as (file, info):
            if info.st_size != asset.taille_octets:
                raise DocumentError("Taille de liste modifiée.")
            data = file.read(MAX_LIST_BYTES + 1)
        if len(data) != asset.taille_octets or sha256(data).hexdigest() != asset.sha256:
            raise DocumentError("Empreinte de liste modifiée.")
    except (OSError, DocumentError):
        raise HTTPException(409, "Cette liste ne correspond plus au fichier de la remise.") from None
    return index.espace_noms, asset, data


def progress(row):
    if row is None:
        return {"status": "published", "year": None}
    counts = load(row["counts"])
    state = "analysed"
    if row["imported_at"]:
        state = "partial" if counts["deferred"] else "imported"
    return {"status": state,
            "year": row["year"], "analysed_at": row["analysed_at"], "imported_at": row["imported_at"],
            **counts}


def catalog_progress(row):
    data = progress(row)
    if data["status"] == "partial":
        data["resume"] = load(row["layout"])
    return data


@router.get("/imports/lists")
def catalog(request: Request, response: Response, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    response.headers["Cache-Control"] = "no-store"
    index, entries = ready_lists(read_intake(request))
    if index is None:
        return {"lists": []}
    with request.app.state.store.transaction() as conn:
        rows = conn.execute("""SELECT * FROM prepared_roster WHERE workspace_id=? AND namespace=?
            ORDER BY analysed_at DESC, year DESC""", (workspace, index.espace_noms))
        known = {}
        for row in rows:
            known.setdefault((row["roster_id"], row["digest"]), row)
    return {"lists": [{"id": asset.roster_id, "group": asset.groupe_id, "count": asset.effectif,
                       "sha256": asset.sha256, **catalog_progress(known.get((asset.roster_id, asset.sha256)))}
                      for asset in entries.values()]}


@router.get("/imports/lists/{identifier}/csv")
def delivered_csv(request: Request, identifier: manifest.Identifier, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    _, _, data = read_roster(read_intake(request), identifier)
    return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def scope(payload, identifier, namespace):
    return payload.workspace, namespace, identifier, payload.sha256, payload.year


def previous(conn, keys):
    return conn.execute("""SELECT * FROM prepared_roster WHERE workspace_id=? AND namespace=?
                           AND roster_id=? AND digest=? AND year=?""", keys).fetchone()


def options_for_file(payload, asset, data):
    try:
        text = data.decode(payload.encoding)
    except UnicodeError:
        raise HTTPException(422, "La liste ne correspond pas à cet encodage. Choisissez un autre encodage.") from None
    values = payload.model_dump(exclude={"csv", "sha256", "encoding", "token"})
    values["default_group"] = payload.default_group or asset.groupe_id
    try:
        return CsvInput(csv=text, **values)
    except ValidationError:
        raise HTTPException(422, "Vérifiez la longueur du groupe et les paramètres de la liste.") from None


def command_digest(payload, asset, namespace):
    values = payload.model_dump(mode="json", exclude={"csv", "token"})
    data = json.dumps([namespace, asset.model_dump(mode="json"), values], sort_keys=True, ensure_ascii=False)
    return sha256(data.encode()).hexdigest()


def layout(payload):
    return payload.model_dump(mode="json", exclude={"csv", "token", "identities"})


def review_input(payload, asset, data, entry):
    csv = options_for_file(payload, asset, data)
    processed = set()
    if entry is not None and entry["imported_at"]:
        processed = set(load(entry["processed_lines"]))
        deferred = set(load(entry["deferred_lines"]))
        if deferred and (layout(payload) != load(entry["layout"]) or set(csv.identities) - deferred):
            raise HTTPException(409, "Reprenez les réglages confirmés et choisissez uniquement les lignes encore en attente.")
        csv = csv.model_copy(update={"identities": {**csv.identities, **dict.fromkeys(processed, -1)}})
    return csv, processed


def review(conn, csv, asset, roots, command, processed):
    preview = csv_preview(conn, csv)
    if not preview["errors"] and preview["detected_rows"] != asset.effectif:
        preview["errors"].append("Le nombre de lignes diffère de l’effectif du manifeste publié.")
    rows = preview["rows"]
    existing = {tuple(row) for row in conn.execute("""SELECT e.student_id,g.name FROM enrollment e
        JOIN school_group g ON g.id=e.group_id WHERE g.workspace_id=? AND g.year=?""", (csv.workspace, csv.year))}
    for row in rows:
        if row["line"] in processed:
            row["action"] = "déjà importée"
        if row["action"] in {"créer", "rattacher"}:
            row["inscriptions_nouvelles"] = [group for group in dict.fromkeys((row["classe"], row["groupe"]))
                                           if group and (row.get("internal_id"), group) not in existing]
    created = {row["student_id"] or -row["line"] for row in rows if row["action"] == "créer"}
    matched = {row["internal_id"] for row in rows if row["action"] == "rattacher"}
    new_enrollments = {(row.get("internal_id") or row["student_id"] or -row["line"], group)
                       for row in rows for group in row.get("inscriptions_nouvelles", [])}
    counts = {"detected": preview["detected_rows"], "pending": preview["pending"],
              "conflicts": len(preview["errors"]),
              "deferred": sum(row["action"] == "laisser en attente" for row in rows),
              "created": len(created), "matched": len(matched), "enrolled": len(new_enrollments)}
    token = None
    if not counts["pending"] and not counts["conflicts"] and counts["created"] + counts["matched"]:
        token = sha256(dump([roots.stamp, command, sorted(processed), rows]).encode()).hexdigest()
    return preview, counts, token


@router.post("/imports/lists/{identifier}/preview")
def preview_roster(request: Request, response: Response, identifier: manifest.Identifier, payload: PublishedOptions):
    authorize(request, payload.workspace)
    response.headers["Cache-Control"] = "no-store"
    roots = read_intake(request)
    namespace, asset, data = read_roster(roots, identifier, payload.sha256)
    command = command_digest(payload, asset, namespace)
    keys = scope(payload, identifier, namespace)
    with request.app.state.store.transaction(write=True) as conn:
        entry = previous(conn, keys)
        csv, processed = review_input(payload, asset, data, entry)
        preview, counts, token = review(conn, csv, asset, roots, command, processed)
        details = {"deferred_lines": load(entry["deferred_lines"]) if entry is not None else []}
        if entry is not None and progress(entry)["status"] == "imported":
            return {**preview, **details, "token": None, "receipt": progress(entry)}
        stamp = now()
        conn.execute("""INSERT INTO prepared_roster(workspace_id,namespace,roster_id,digest,year,
            analysed_at,preview_token,command_digest,counts) VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(workspace_id,namespace,roster_id,digest,year) DO UPDATE SET
              analysed_at=excluded.analysed_at, preview_token=excluded.preview_token,
              command_digest=excluded.command_digest,
              counts=CASE WHEN prepared_roster.imported_at IS NULL THEN excluded.counts ELSE prepared_roster.counts END""",
                     (*keys, stamp, token, command, dump(counts)))
        return {**preview, **details, "token": token, "receipt": progress(previous(conn, keys))}


@router.post("/imports/lists/{identifier}/import")
def confirm_roster(request: Request, response: Response, identifier: manifest.Identifier, payload: Confirmation):
    authorize(request, payload.workspace)
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.store.transaction(write=True) as conn:
        roots = read_intake(request)
        namespace, asset, data = read_roster(roots, identifier, payload.sha256)
        command = command_digest(payload, asset, namespace)
        keys = scope(payload, identifier, namespace)
        entry = previous(conn, keys)
        if entry is not None:
            recorded = conn.execute("""SELECT * FROM prepared_roster_confirmation WHERE token=? AND roster_id=?""",
                                    (payload.token, entry["id"])).fetchone()
            if recorded is not None and recorded["command_digest"] == command:
                return load(recorded["result"])
        if entry is None or entry["preview_token"] != payload.token or entry["command_digest"] != command:
            raise HTTPException(409, "La version ou les choix de la liste ont changé. Actualisez l’aperçu.")
        csv, processed = review_input(payload, asset, data, entry)
        preview, counts, token = review(conn, csv, asset, roots, command, processed)
        if token != payload.token:
            raise HTTPException(409, "Les inscriptions ou les identités ont changé. Actualisez l’aperçu.")
        deferred = [row["line"] for row in preview["rows"] if row["action"] == "laisser en attente"]
        processed.update(row["line"] for row in preview["rows"] if row["action"] in {"créer", "rattacher"})
        import_csv(conn, csv)
        if entry["imported_at"]:
            initial = load(entry["counts"])
            for field in ("created", "matched", "enrolled"):
                counts[field] += initial[field]
        conn.execute("""UPDATE prepared_roster SET imported_at=?,counts=?,layout=?,processed_lines=?,deferred_lines=?
                        WHERE id=?""", (now(), dump(counts), dump(layout(payload)), dump(sorted(processed)),
                                        dump(deferred), entry["id"]))
        result = progress(previous(conn, keys))
        conn.execute("INSERT INTO prepared_roster_confirmation VALUES(?,?,?,?)",
                     (payload.token, entry["id"], command, dump(result)))
        return result
