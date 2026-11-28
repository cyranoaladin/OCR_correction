"""Local policies, individual data exports and supervised erasure."""

from datetime import datetime, timedelta
import hashlib
import hmac
import sqlite3
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .copies import current
from .pap_jobs import BLOCKING as PAP_BLOCKING, tasks_for_student
from .backup import BackupError, _references
from .purge_registry import BLOB_ID, RegistryError, finish_cleanup, registry_location, registry_lock, stage_purge
from .shared_erasure import (check_no_live_reference, check_verified_stamps, residual_history_conflict,
                             residual_roles, separate_sources, separation_plan, verify_separation)
from .store import all_rows, audit, dump, load, now, one

KEY = "privacy"
ACTIVE_STATES = {"queued", "running", "paused", "pausing", "cancelling", "outcome_unknown"}
SHARED_BLOCKERS = {"shared_source", "shared_container", "shared_image", "prepared_origin"}
SOURCE_DISSOCIATION = "dissociation de dossier avec source résiduelle"
SOURCE_ERASURE = "séparation de sources pour purge"
TextLine = Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)]
Days = Annotated[int, Field(ge=1, le=36_500, strict=True)]


def _same_origin_navigation(request: Request):
    # Browsers may omit Origin on GET navigations from another site.
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez cette fonction depuis l’Atelier local.")


router = APIRouter(dependencies=[Depends(_same_origin_navigation)])


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Retention(PolicyModel):
    active_days: Days | None = None
    exports_days: Days | None = None
    backups_days: Days | None = None


class Processor(PolicyModel):
    name: TextLine
    purpose: TextLine
    location: TextLine = ""
    note: TextLine = ""


class PrivacySettings(PolicyModel):
    version: int = Field(default=1, ge=1, strict=True)
    establishment: TextLine = ""
    jurisdiction: TextLine = ""
    controller: TextLine = ""
    privacy_contact: TextLine = ""
    notice: str = Field(default="", max_length=16_000)
    retention: Retention = Field(default_factory=Retention)
    processors: list[Processor] = Field(default_factory=list, max_length=30)


def settings_for(conn):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()
    return PrivacySettings.model_validate_json(row["value"]) if row else PrivacySettings()


def update_settings(conn, supplied):
    saved = settings_for(conn)
    if saved.version != supplied.version:
        raise HTTPException(409, {
            "message": "La politique de confidentialité a changé. Rechargez avant d’enregistrer.",
            "current_version": saved.version,
        })
    changed = supplied.model_copy(update={"version": saved.version + 1})
    conn.execute("""INSERT INTO settings(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (KEY, changed.model_dump_json()))
    return changed


def _student(conn, identifier):
    return one(conn, "SELECT id,workspace_id,student_id,nom,prenom FROM student WHERE id=?", (identifier,),
               "Cet élève ne figure pas dans l’Atelier.")


def _roster(conn, identifier):
    rows = all_rows(conn, """SELECT r.assessment_id,r.attendance,r.identity,a.title,a.date,a.profile,a.variant
                   FROM roster r JOIN assessment a ON a.id=r.assessment_id
                   WHERE r.student_id=? ORDER BY a.date,a.id""", (identifier,))
    return [{**row, "identity": load(row["identity"])} for row in rows]


def _copy_records(conn, identifier):
    active = all_rows(conn, "SELECT id,assessment_id,student_id FROM submission WHERE student_id=? ORDER BY id",
                      (identifier,))
    revisions = all_rows(conn, """SELECT r.copy_id,r.version,r.date,r.kind,r.data,
                    s.assessment_id,s.student_id AS current_student_id
                    FROM copy_revision r JOIN submission s ON s.id=r.copy_id
                    WHERE json_extract(r.data,'$.student_id')=? ORDER BY r.copy_id,r.version""", (identifier,))
    snapshots = all_rows(conn, """SELECT n.id,n.copy_id,n.created_at,n.data,s.final_id,
                    s.assessment_id,s.student_id AS current_student_id
                    FROM snapshot n JOIN submission s ON s.id=n.copy_id
                    WHERE json_extract(n.data,'$.student.id')=? ORDER BY n.copy_id,n.id""", (identifier,))
    return active, revisions, snapshots


def _ids_for_pages(pages):
    return {page["id"] for page in pages if "id" in page}


def _record_pages(revisions, snapshots):
    for row in revisions:
        yield from load(row["data"])["pages"]
    for row in snapshots:
        yield from load(row["data"])["copy"]["pages"]


def _pages(conn, active_ids, related):
    return all_rows(conn, """SELECT p.*, f.digest AS original_digest,f.container_digest,f.assessment_id,
                    a.copy_id,a.position,s.student_id
                    FROM source_page p JOIN source_file f ON f.id=p.file_id
                    LEFT JOIN assignment a ON a.page_id=p.id LEFT JOIN submission s ON s.id=a.copy_id
                    WHERE a.copy_id IN (SELECT value FROM json_each(?))
                        OR p.id IN (SELECT value FROM json_each(?))
                    ORDER BY p.file_id,p.number""", (dump(sorted(active_ids)), dump(sorted(related))))


def _page_details(page):
    return {key: page[key] for key in ("id", "file_id", "number", "position", "digest",
                                      "thumbnail", "width", "height", "rotation", "source_rotation", "blank")
            if key in page}


def _assessment_details(assessment):
    return {key: assessment[key] for key in ("id", "title", "date", "profile", "version", "variant", "rounding",
                                            "rubric") if key in assessment}


def _copy_details(copy, *, pages=False):
    keys = ("id", "assessment_id", "attempt", "version", "page_ids", "complete", "attendance", "regions",
            "decisions", "proposals", "annotations", "masks", "feedback", "score", "final_id", "finalized",
            "pedagogical_state", "status", "copy_summary", "feedback_origin", "summary_origin", "annotation_origins")
    result = {key: copy[key] for key in keys if key in copy}
    if pages:
        result["pages"] = [_page_details(page) for page in copy["pages"]]
    return result


def _transforms(conn, page_ids):
    exists = conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='image_transform'").fetchone()
    if not exists or not page_ids:
        return []
    data = all_rows(conn, """SELECT id,page_id,digest,parameters,geometry,created_at FROM image_transform
                     WHERE page_id IN (SELECT value FROM json_each(?)) ORDER BY id""",
                    (dump(sorted(page_ids)),))
    return [{**row, "parameters": load(row["parameters"]), "geometry": load(row["geometry"])} for row in data]


def _cas(pages, transforms):
    relations = {}
    for page in pages:
        for field, kind in (("digest", "page_jpeg"), ("thumbnail", "thumbnail_jpeg"),
                            ("original_digest", "source"), ("container_digest", "container")):
            digest = page.get(field)
            if digest:
                relations.setdefault((kind, digest), set()).add(page["id"])
    for transform in transforms:
        relations.setdefault(("derived_image", transform["digest"]), set()).add(transform["page_id"])
    return [{"kind": kind, "sha256": digest, "page_ids": sorted(page_ids)}
            for (kind, digest), page_ids in sorted(relations.items())]


def _transferred_records(records, identifier):
    return [row for row in records if row["current_student_id"] != identifier]


def _can_show_historical(pages, available):
    return _ids_for_pages(pages) <= available


def student_export(conn, identifier):
    from .student_summaries import accepted_summary, is_current

    student = _student(conn, identifier)
    summary_job, summary = accepted_summary(conn, identifier)
    if summary:
        summary["state"] = "current" if is_current(None, conn, summary_job, load(summary_job["payload"]),
                                                   check_connection=False) else "stale"
    active, revisions, snapshots = _copy_records(conn, identifier)
    active_ids = {row["id"] for row in active}
    own_revisions = [row for row in revisions if row["current_student_id"] == identifier]
    own_snapshots = [row for row in snapshots if row["current_student_id"] == identifier]
    related = _ids_for_pages(_record_pages(own_revisions, own_snapshots))
    pages = [page for page in _pages(conn, active_ids, related)
             if page["student_id"] in (None, identifier)]
    authorized_pages = _ids_for_pages(pages)
    transforms = _transforms(conn, authorized_pages)
    copies = []
    for record in active:
        copy_id = record["id"]
        active_copy = current(conn, copy_id, history=False)
        history = []
        for row in own_revisions:
            if row["copy_id"] == copy_id:
                data = load(row["data"])
                show = _can_show_historical(data["pages"], authorized_pages)
                history.append({"version": row["version"], "date": row["date"], "kind": row["kind"],
                                "withheld": not show, "data": _copy_details(data, pages=True) if show else None})
        prior = []
        for row in own_snapshots:
            if row["copy_id"] == copy_id:
                snap = load(row["data"])
                show = _can_show_historical(snap["copy"]["pages"], authorized_pages)
                details = {"assessment": _assessment_details(snap["assessment"]), "student": snap["student"],
                           "copy": _copy_details(snap["copy"], pages=True), "score": snap["score"]} if show else {}
                prior.append({"id": row["id"], "created_at": row["created_at"],
                              "current": row["id"] == row["final_id"], "withheld": not show, **details})
        copies.append({"copy": _copy_details(active_copy["copy"]),
                       "assessment": _assessment_details(active_copy["assessment"]),
                       "pages": [_page_details(page) for page in active_copy["pages"]],
                       "history": history, "snapshots": prior})

    previous = [{"copy_id": row["copy_id"], "date": row["date"], "assessment_id": row["assessment_id"],
                 "previous_version": row["version"], "kind": "previous_assignment"}
                for row in _transferred_records(revisions, identifier)]
    previous.extend({"copy_id": row["copy_id"], "date": row["created_at"], "assessment_id": row["assessment_id"],
                     "previous_snapshot": row["id"], "kind": "previous_snapshot_assignment"}
                    for row in _transferred_records(snapshots, identifier))
    return {
        "schema_version": "1.0",
        "created_at": now(),
        "student": student,
        "enrollments": all_rows(conn, """SELECT g.id,g.name,g.year FROM enrollment e
                         JOIN school_group g ON g.id=e.group_id WHERE e.student_id=? ORDER BY g.year,g.name,g.id""",
                               (identifier,)),
        "roster": _roster(conn, identifier),
        "copies": copies,
        **({"student_summary": summary} if summary else {}),
        "historical_associations": previous,
        "image_transforms": transforms,
        "cas": _cas(pages, transforms),
    }


def _shared_sources(conn, pages):
    page_ids = _ids_for_pages(pages)
    file_ids = {page["file_id"] for page in pages}
    originals = sorted({page["original_digest"] for page in pages})
    containers = sorted({page["container_digest"] for page in pages if page["container_digest"]})
    links = all_rows(conn, """SELECT f.id,f.digest,f.container_digest,p.id AS page_id,a.copy_id
                      FROM source_file f LEFT JOIN source_page p ON p.file_id=f.id
                      LEFT JOIN assignment a ON a.page_id=p.id
                      WHERE f.digest IN (SELECT value FROM json_each(?))
                         OR f.container_digest IN (SELECT value FROM json_each(?))
                         OR f.digest IN (SELECT value FROM json_each(?))
                         OR f.container_digest IN (SELECT value FROM json_each(?))""",
                     (dump(originals), dump(containers), dump(containers), dump(originals)))
    shared = set()
    bundled = set()
    outside = {page["id"] for page in pages if page["copy_id"] is None}
    for item in links:
        if item["page_id"] in page_ids:
            continue
        if item["digest"] in originals or item["container_digest"] in originals:
            shared.add(item["digest"] if item["digest"] in originals else item["container_digest"])
        if item["container_digest"] in containers or item["digest"] in containers:
            bundled.add(item["container_digest"] if item["container_digest"] in containers else item["digest"])
        if item["id"] in file_ids and item["page_id"] and item["copy_id"] is None:
            outside.add(item["page_id"])
    return shared, bundled, outside


def _shared_images(conn, media, page_ids, file_ids):
    hashes = sorted({item["sha256"] for item in media
                     if item["kind"] in {"page_jpeg", "thumbnail_jpeg", "derived_image"}})
    if not hashes:
        return set()
    selected = dump(hashes)
    other = all_rows(conn, """SELECT id,digest,thumbnail FROM source_page
                     WHERE id NOT IN (SELECT value FROM json_each(?))
                       AND (digest IN (SELECT value FROM json_each(?))
                            OR thumbnail IN (SELECT value FROM json_each(?)))""",
                     (dump(sorted(page_ids)), selected, selected))
    shared = {value for page in other for value in (page["digest"], page["thumbnail"]) if value in hashes}
    owned_files = dump(sorted(file_ids))
    originals = conn.execute("""
        SELECT digest FROM source_file WHERE id NOT IN (SELECT value FROM json_each(?))
          AND digest IN (SELECT value FROM json_each(?))
        UNION
        SELECT container_digest FROM source_file WHERE id NOT IN (SELECT value FROM json_each(?))
          AND container_digest IN (SELECT value FROM json_each(?))""",
                             (owned_files, selected, owned_files, selected))
    shared.update(row[0] for row in originals)
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='image_transform'").fetchone():
        derived = conn.execute("""SELECT digest FROM image_transform
                        WHERE page_id NOT IN (SELECT value FROM json_each(?))
                          AND digest IN (SELECT value FROM json_each(?))""",
                               (dump(sorted(page_ids)), selected))
        shared.update(row[0] for row in derived)
    return shared


def _jobs(conn, active, linked, candidate_digests, evaluation_ids, page_ids, identifier):
    return all_rows(conn, """SELECT id,kind,state,target,created_at,updated_at,charged,
                    CASE WHEN kind='import' THEN json_extract(payload,'$.digest') END AS import_digest FROM job
           WHERE (kind IN ('read','grade','verify','feedback','read_local','python_check','math_check','identity_detect','copy_pdf')
                  AND target IN (SELECT value FROM json_each(?)))
           OR (kind='student_summary' AND target=?)
           OR (kind='image_variant' AND target IN (SELECT value FROM json_each(?)))
           OR (kind='import' AND (json_extract(payload,'$.digest') IN (SELECT value FROM json_each(?))
                 OR (target IN (SELECT value FROM json_each(?))
                     AND state IN ('queued','running','paused','pausing','cancelling','outcome_unknown'))))
           ORDER BY id""",
                    (dump(sorted(active | linked)), identifier, dump(sorted(page_ids)),
                     dump(sorted(candidate_digests)), dump(sorted(evaluation_ids))))


def _unverified_containers(conn, containers):
    if not containers:
        return set()
    checked = conn.execute("""SELECT json_extract(payload,'$.digest') FROM job
        WHERE kind='import' AND state='succeeded' AND json_array_length(result,'$.errors')=0
          AND json_extract(payload,'$.digest') IN (SELECT value FROM json_each(?))""",
                           (dump(sorted(containers)),))
    return set(containers) - {row[0] for row in checked}


def _retention(conn, roster):
    policy = settings_for(conn).retention
    days = policy.active_days
    cutoff = (datetime.now(ZoneInfo("Africa/Tunis")).date() - timedelta(days=days)).isoformat() if days else None
    expired = [record["assessment_id"] for record in roster if cutoff and record["date"] <= cutoff]
    return {**policy.model_dump(), "active_cutoff": cutoff, "active_due_count": len(expired),
            "active_due_assessment_ids": expired,
            "basis": "Date de l’évaluation en fuseau Africa/Tunis. Les exports et archives suivent leur propre date."}


def _issue(blockers, code, values, message):
    if values:
        blockers.append({"code": code, "count": len(values), "message": message})


def _active_file_writes(conn):
    return conn.execute("""SELECT id FROM job WHERE kind IN ('import','image_variant','prepared_import')
        AND state IN ('running','pausing','cancelling')""").fetchall()


def _historical_conflicts(conn, identifier, copies, pages):
    owned, assets = dump(sorted(copies)), dump(sorted(pages))
    return {row[0] for row in conn.execute("""
        SELECT r.copy_id FROM copy_revision r WHERE
            (r.copy_id IN (SELECT value FROM json_each(?))
             AND json_extract(r.data,'$.student_id') IS NOT NULL
             AND json_extract(r.data,'$.student_id')<>?)
            OR (r.copy_id NOT IN (SELECT value FROM json_each(?))
                AND EXISTS (SELECT 1 FROM json_each(r.data,'$.pages')
                    WHERE json_extract(value,'$.id') IN (SELECT value FROM json_each(?))))
        UNION
        SELECT s.copy_id FROM snapshot s WHERE
            (s.copy_id IN (SELECT value FROM json_each(?))
             AND json_extract(s.data,'$.student.id') IS NOT NULL
             AND json_extract(s.data,'$.student.id')<>?)
            OR (s.copy_id NOT IN (SELECT value FROM json_each(?))
                AND EXISTS (SELECT 1 FROM json_each(s.data,'$.copy.pages')
                    WHERE json_extract(value,'$.id') IN (SELECT value FROM json_each(?))))
        """, (owned, identifier, owned, assets, owned, identifier, owned, assets))}


def _purge_scope(conn, identifier):
    student = _student(conn, identifier)
    roster = _roster(conn, identifier)
    active, revisions, snapshots = _copy_records(conn, identifier)
    owned = {row["id"] for row in active}
    transferred = {row["copy_id"] for row in _transferred_records([*revisions, *snapshots], identifier)}
    pages = _pages(conn, owned, _ids_for_pages(_record_pages(revisions, snapshots)))
    page_ids = _ids_for_pages(pages)
    files = _cas(pages, _transforms(conn, page_ids))
    prepared_origins = all_rows(conn, """SELECT original.digest, page.page_id
        FROM prepared_page page JOIN prepared_origin original ON original.id=page.origin_id
        WHERE page.page_id IN (SELECT value FROM json_each(?))""", (dump(sorted(page_ids)),))
    prepared = {}
    for source in prepared_origins:
        prepared.setdefault(source["digest"], []).append(source["page_id"])
    for digest, linked_pages in sorted(prepared.items()):
        files.append({"kind": "source", "sha256": digest, "page_ids": sorted(linked_pages)})
    originals = {item["sha256"] for item in files if item["kind"] in {"source", "container"}}
    containers = {item["sha256"] for item in files if item["kind"] == "container"}
    shared, bundled, outside = _shared_sources(conn, pages)
    other_copies = {page["copy_id"] for page in pages if page["copy_id"] and page["copy_id"] not in owned}
    jobs = _jobs(conn, owned, transferred, originals, {record["assessment_id"] for record in roster}, page_ids, identifier)
    blockers = []
    linked_circuits = [row[0] for row in conn.execute(
        "SELECT DISTINCT assessment_id FROM circuit_copy_source WHERE student_id=? ORDER BY assessment_id", (identifier,))]
    _issue(blockers, "circuit_actif", linked_circuits,
           "Une copie est liée à un circuit enseignant. Son retrait doit couvrir le dossier de correction et le journal.")
    _issue(blockers, "prepared_origin", prepared, "Le scan d’origine d’une copie préparée est conservé. Sa partition pour un effacement intégral n’est pas démontrée.")
    _issue(blockers, "shared_source", shared, "Un original PDF ou image est aussi lié à des pages hors du dossier de l’élève.")
    _issue(blockers, "shared_container", bundled, "Un ZIP contient également des fichiers hors du dossier de l’élève.")
    _issue(blockers, "unverified_container", _unverified_containers(conn, containers),
           "Le journal de l’import ne confirme pas le traitement complet d’un ZIP d’origine.")
    _issue(blockers, "unassigned_pages", outside, "Des pages du même original restent sans attribution confirmée.")
    file_ids = {page["file_id"] for page in pages}
    shared_images = _shared_images(conn, files, page_ids, file_ids)
    _issue(blockers, "shared_image", shared_images,
           "Une image ou miniature de même empreinte reste référencée par une autre page.")
    historical = _historical_conflicts(conn, identifier, owned, page_ids)
    _issue(blockers, "reassigned_copy", transferred | other_copies | historical,
           "Une copie ou page historiquement liée à cet élève est aujourd’hui ailleurs.")
    _issue(blockers, "active_jobs", [job for job in jobs if job["state"] in ACTIVE_STATES],
           "Au moins un traitement lié peut encore modifier les données.")
    private_tasks = tasks_for_student(conn, identifier)
    _issue(blockers, "active_pap_task", [task for task in private_tasks if task["state"] in PAP_BLOCKING],
           "Attendez la fin de l’écriture de la pièce privée ou annulez sa préparation avant la purge.")
    _issue(blockers, "active_file_writes", _active_file_writes(conn),
           "Une préparation de fichiers utilise le stockage. Attendez sa fin avant de confirmer.")
    retained = shared | bundled | shared_images | prepared.keys()
    retained_files = [item for item in files if item["sha256"] in retained]
    can_dissociate = bool(shared or bundled or prepared) and all(item["code"] in SHARED_BLOCKERS for item in blockers)
    kept_files = {row[0] for row in conn.execute("""
        SELECT DISTINCT file_id FROM source_page WHERE file_id IN (SELECT value FROM json_each(?))
            AND id NOT IN (SELECT value FROM json_each(?))""",
        (dump(sorted(file_ids)), dump(sorted(page_ids))))}
    restricted = all_rows(conn, """SELECT id,version,student_id FROM pap_document
        WHERE student_id=? OR (student_id IS NULL AND candidate_id=?) ORDER BY id""", (identifier, identifier))
    restricted_applications = all_rows(conn, """SELECT id,version FROM pap_application
        WHERE student_id=? ORDER BY id""", (identifier,))
    restricted_measures = all_rows(conn, """SELECT reference,max(version) AS version
        FROM pap_measure WHERE document_id IN (SELECT id FROM pap_document WHERE student_id=?)
        GROUP BY reference ORDER BY reference""", (identifier,))
    scope = [student, active, revisions, snapshots, pages, files, jobs, roster, sorted(kept_files), retained_files,
             restricted, restricted_applications, restricted_measures, private_tasks]
    mode = "dissociation" if can_dissociate else "suppression"
    token = hashlib.sha256(dump([mode, scope]).encode("utf-8")).hexdigest()
    separation = separation_plan(conn, pages, shared, bundled) if can_dissociate and not (shared_images or prepared) else None
    shared_purge = None
    if separation is not None:
        shared_purge = {
            "preview_token": hashlib.sha256(dump(["séparation", scope, separation]).encode("utf-8")).hexdigest(),
            "retired_sources": separation["retired"],
            "retained_page_ids": [page["id"] for page in separation["kept"]],
            "rasterized_page_ids": [page["id"] for page in separation["raster"]],
        }
    kept_imports = [job["id"] for job in jobs
                    if job["import_digest"] in retained and job["state"] in {"succeeded", "awaiting_review"}]
    return ({
        "status": "bloqué" if blockers else "aperçu",
        "deletion_available": not blockers,
        "preview_token": None if blockers else token,
        "dissociation_available": can_dissociate,
        "dissociation_token": token if can_dissociate else None,
        "shared_purge": shared_purge,
        "retained_files": retained_files,
        "blockers": blockers,
        "counts": {"enrollments": conn.execute("SELECT count(*) FROM enrollment WHERE student_id=?",
                                                 (identifier,)).fetchone()[0],
                   "roster_entries": len(roster), "copies": len(owned), "revisions": len(revisions),
                   "snapshots": len(snapshots), "pages": len(page_ids), "jobs": len(jobs),
                   "files": len({item["sha256"] for item in files}),
                   "pap_documents": sum(item["student_id"] is not None for item in restricted),
                   "pap_uncertain_associations": sum(item["student_id"] is None for item in restricted),
                   "pap_applications": len(restricted_applications), "pap_tasks": len(private_tasks)},
        "files": [{**item, "shared_original": item["sha256"] in (shared | bundled | prepared.keys())} for item in files],
        "retention": _retention(conn, roster),
        "manual_scope": {
            "files": "Vérifier les originaux et les dérivés référencés, y compris les lots et les fichiers non attribués.",
            "exports": "Traiter séparément les PDF, CSV, ZIP, JSON et impressions déjà sortis de l’Atelier.",
            "backups": "Le registre bloque les restaurations antérieures à la suppression. Appliquez la durée de conservation des archives.",
            "providers": "Vérifier les transmissions déclarées et les possibilités de traitement chez le fournisseur.",
        },
    }, {"copies": owned, "pages": page_ids, "source_files": file_ids - kept_files,
        "page_assessments": {page["id"]: page["assessment_id"] for page in pages},
        "page_digests": sorted({page["digest"] for page in pages if not page["blank"]}),
        "jobs": [job for job in jobs if job["id"] not in kept_imports], "kept_imports": kept_imports,
        "pap_job_ids": [task["job_id"] for task in private_tasks],
        "separation": separation, "shared_jobs": jobs})


def purge_impact(conn, identifier):
    return _purge_scope(conn, identifier)[0]


def _trim_import_history(conn, plan):
    if not plan["kept_imports"]:
        return
    filenames = {row[0] for row in conn.execute("""
        SELECT name FROM source_file WHERE id IN (SELECT value FROM json_each(?))""",
        (dump(sorted(plan["source_files"])),))}
    for job_id in plan["kept_imports"]:
        row = conn.execute("SELECT result FROM job WHERE id=?", (job_id,)).fetchone()
        if not row["result"]:
            continue
        result = load(row["result"])
        file_ids = [key for key in result.get("file_ids", []) if key not in plan["source_files"]]
        page_ids = [key for key in result.get("page_ids", []) if key not in plan["pages"]]
        if file_ids == result.get("file_ids", []) and page_ids == result.get("page_ids", []):
            continue
        result.update(
            file_ids=file_ids, page_ids=page_ids,
            duplicates=[item for item in result.get("duplicates", [])
                        if item.get("page_id") not in plan["pages"] and item.get("matches") not in plan["pages"]
                        and item.get("file") not in filenames],
            errors=[item for item in result.get("errors", []) if item.get("name") not in filenames],
        )
        conn.execute("UPDATE job SET result=? WHERE id=?", (dump(result), job_id))


def _record_residual_sources(conn, plan, retained_files):
    by_assessment = {}
    assessments = plan["page_assessments"]
    for item in retained_files:
        if item["kind"] not in {"source", "container"}:
            continue
        for page_id in item["page_ids"]:
            by_assessment.setdefault(assessments[page_id], set()).add(item["sha256"])
    for assessment, digests in by_assessment.items():
        audit(conn, SOURCE_DISSOCIATION, assessment, {"digests": sorted(digests)})


def residual_source(conn, assessment, digest, *, document_kind="scan"):
    return _blocked_source(conn, assessment, [digest], document_kind)


def _blocked_source(conn, assessment, digests, document_kind):
    return conn.execute("""SELECT 1 FROM audit, json_each(audit.data,'$.digests') AS source
        WHERE source.value IN (SELECT value FROM json_each(?))
          AND (audit.kind=? OR (audit.kind=? AND audit.entity=? AND ?='scan')) LIMIT 1""",
                        (dump(digests), SOURCE_ERASURE, SOURCE_DISSOCIATION, assessment, document_kind)).fetchone() is not None


class PurgedImport(HTTPException):
    def __init__(self, detail):
        super().__init__(status_code=409, detail=detail)


def has_import_purge_guard(conn, assessment_id, document_kind):
    return conn.execute("""SELECT 1 FROM audit
        WHERE (kind=? AND (json_array_length(data,'$.digests')>0
                  OR json_array_length(data,'$.page_digests')>0))
          OR (kind=? AND entity=? AND ?='scan' AND json_array_length(data,'$.digests')>0)
        LIMIT 1""", (SOURCE_ERASURE, SOURCE_DISSOCIATION, assessment_id, document_kind)).fetchone() is not None


def validate_import_against_purge(conn, assessment_id, records, document_kind):
    sources = [item for item in records if "error" not in item]
    digests = sorted({item[field] for item in records for field in ("digest", "container_digest", "rejected_digest")
                      if item.get(field)})
    if _blocked_source(conn, assessment_id, digests, document_kind):
        raise PurgedImport("L’import contient une source visée par une purge ou une dissociation.")
    pages = sorted({page["digest"] for item in sources for page in item["pages"] if not page["blank"]})
    if conn.execute("""SELECT 1 FROM audit, json_each(audit.data,'$.page_digests') AS page
        WHERE audit.kind=? AND page.value IN (SELECT value FROM json_each(?)) LIMIT 1""",
                    (SOURCE_ERASURE, dump(pages))).fetchone():
        raise PurgedImport("L’import reproduit exactement une page non blanche visée par une purge.")


def _trim_prepared_history(conn, student_id, copy_ids):
    owned = all_rows(conn, """SELECT assessment_id,lot_id,external_id FROM prepared_copy
        WHERE copy_id IN (SELECT value FROM json_each(?))""", (copy_ids,))
    redacted = {(item["assessment_id"], item["lot_id"], item["external_id"]) for item in owned}
    for job in all_rows(conn, """SELECT id,target,payload,result FROM job WHERE kind='prepared_import'"""):
        payload = load(job["payload"])
        picks = payload["copies"]
        unrelated = [pick for pick in picks if pick["student"] != student_id
                     and (job["target"], payload["lot"], pick["copy_id"]) not in redacted]
        if len(unrelated) != len(picks):
            result = load(job["result"]) if job["result"] else None
            if result and "copy_ids" in result:
                removed = set(load(copy_ids))
                result["copy_ids"] = [key for key in result["copy_ids"] if key not in removed]
            payload["copies"] = unrelated
            conn.execute("UPDATE job SET payload=?,result=? WHERE id=?",
                         (dump(payload), dump(result) if result else None, job["id"]))
    conn.execute("""UPDATE prepared_copy SET decisions='{}',validation='{}'
        WHERE copy_id IN (SELECT value FROM json_each(?))""", (copy_ids,))


def _redact_identity_suggestions(conn, student_id):
    for row in all_rows(conn, """SELECT id,result FROM job WHERE kind='identity_detect' AND result IS NOT NULL
        AND EXISTS (SELECT 1 FROM json_each(result,'$.candidate_ids') WHERE value=?)""", (student_id,)):
        result = load(row["result"])
        result["candidate_ids"] = [value for value in result["candidate_ids"] if value != student_id]
        result["multiple"] = len(result["candidate_ids"]) > 1
        for region in result["regions"]:
            region["candidate_ids"] = [value for value in region["candidate_ids"] if value != student_id]
        result["regions"] = [region for region in result["regions"] if region["candidate_ids"]]
        conn.execute("UPDATE job SET result=? WHERE id=?", (dump(result), row["id"]))


def _delete_dossier(conn, identifier, plan):
    _redact_identity_suggestions(conn, identifier)
    _trim_import_history(conn, plan)
    copies = dump(sorted(plan["copies"]))
    _trim_prepared_history(conn, identifier, copies)
    pages = dump(sorted(plan["pages"]))
    job_ids = dump(sorted({job["id"] for job in plan["jobs"]} | set(plan["pap_job_ids"])))
    for table, column, identifiers in (
        ("job_event", "job_id", job_ids), ("job", "id", job_ids),
        ("image_transform", "page_id", pages), ("assignment", "page_id", pages),
        ("snapshot", "copy_id", copies), ("source_page", "id", pages),
        ("source_file", "id", dump(sorted(plan["source_files"]))),
    ):
        conn.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT value FROM json_each(?))", (identifiers,))
    conn.execute("""DELETE FROM audit WHERE kind IN ('provider_attempt','api_send','student_summary_review')
        AND entity IN (SELECT value FROM json_each(?))""", (job_ids,))
    # The aggregate cost of completed requests must survive erasure of their content.
    charge = sum(job["charged"] for job in plan["jobs"])
    if charge:
        conn.execute("""INSERT INTO settings(key,value) VALUES ('privacy.aggregate_micros',?)
            ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(settings.value AS INTEGER)+excluded.value AS TEXT)""",
                     (str(charge),))
    conn.execute("""DELETE FROM audit WHERE entity IN (SELECT value FROM json_each(?)) AND (
        EXISTS (SELECT 1 FROM copy_revision r WHERE r.copy_id=audit.entity AND r.kind=audit.kind)
        OR kind IN ('restauration de lecture et annotations','restauration de décision','région délimitée sur aperçu',
                    'feedback_api_review'))""",
                 (copies,))
    conn.execute("""UPDATE audit SET data=json_set(json_remove(data,'$.reason'),'$.participants',
        (SELECT json_group_array(value) FROM json_each(data,'$.participants')
         WHERE value NOT IN (SELECT value FROM json_each(?))))
        WHERE kind='calibration de barème' AND EXISTS (
            SELECT 1 FROM json_each(data,'$.participants') WHERE value IN (SELECT value FROM json_each(?)))""",
                 (copies, copies))
    conn.execute("DELETE FROM copy_revision WHERE copy_id IN (SELECT value FROM json_each(?))", (copies,))
    conn.execute("DELETE FROM submission WHERE id IN (SELECT value FROM json_each(?))", (copies,))
    conn.execute("DELETE FROM roster WHERE student_id=?", (identifier,))
    conn.execute("DELETE FROM enrollment WHERE student_id=?", (identifier,))
    conn.execute("DELETE FROM student WHERE id=?", (identifier,))


class PurgeConfirmation(PolicyModel):
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_external: Literal[True]


class DissociationConfirmation(PurgeConfirmation):
    acknowledge_retained_source: Literal[True]


class SharedPurgeConfirmation(PurgeConfirmation):
    acknowledge_source_changes: Literal[True]


def purge_dossier(store, identifier, confirmation):
    return _remove_dossier(store, identifier, confirmation, dissociate=False)


def _remove_dossier(store, identifier, confirmation, *, dissociate):
    path = registry_location(store.root)
    action = "dissociation" if dissociate else "suppression"
    try:
        with registry_lock(path) as records:
            with store.transaction(write=True, secure_delete=True) as conn:
                impact, plan = _purge_scope(conn, identifier)
                availability = "dissociation_available" if dissociate else "deletion_available"
                if not impact[availability]:
                    raise HTTPException(409, {"message": f"La {action} est bloquée par les liens du dossier.",
                                             "blockers": impact["blockers"]})
                token_key = "dissociation_token" if dissociate else "preview_token"
                if not hmac.compare_digest(impact[token_key], confirmation.preview_token):
                    raise HTTPException(409, "Le dossier a changé. Actualisez l’aperçu avant de confirmer.")
                retained = {item["sha256"] for item in impact["retained_files"]} if dissociate else set()
                blobs = {item["sha256"] for item in impact["files"]} - retained
                state = stage_purge(store, conn, path, records, blobs)
                _delete_dossier(conn, identifier, plan)
                check_no_live_reference(conn, blobs)
                if dissociate:
                    _record_residual_sources(conn, plan, impact["retained_files"])
                elif blobs:
                    audit(conn, SOURCE_ERASURE, None, {
                        "digests": sorted({item["sha256"] for item in impact["files"]
                                           if item["kind"] in {"source", "container"}}),
                        "page_digests": plan["page_digests"],
                    })
            pending = not finish_cleanup(store, path, records, state)
    except RegistryError as error:
        raise HTTPException(409, str(error)) from None
    except sqlite3.Error:
        raise HTTPException(503, f"La {action} a été interrompue. Redémarrez l’Atelier pour reprendre.") from None
    outcome = {"status": "dissocié" if dissociate else "supprimé",
               "counts": impact["counts"], "cleanup_pending": pending, "archives_before_purge": "bloquées"}
    if dissociate:
        outcome["retained_files"] = impact["retained_files"]
    return outcome


def _confirmed_shared_scope(conn, identifier, confirmation):
    impact, plan = _purge_scope(conn, identifier)
    preview = impact["shared_purge"]
    if not preview:
        raise HTTPException(409, "L’attribution des pages ou la provenance des sources ne permet pas cette purge.")
    if not hmac.compare_digest(preview["preview_token"], confirmation.preview_token):
        raise HTTPException(409, "Le dossier ou le lot a changé. Actualisez l’aperçu avant de confirmer.")
    return impact, plan, preview


def purge_shared_dossier(store, identifier, confirmation):
    path = registry_location(store.root)
    try:
        with store.transaction() as conn:
            _, initial, _ = _confirmed_shared_scope(conn, identifier, confirmation)
        proof = verify_separation(store, initial["separation"])
        with registry_lock(path) as records:
            with store.transaction(write=True, secure_delete=True) as conn:
                impact, plan, preview = _confirmed_shared_scope(conn, identifier, confirmation)
                check_verified_stamps(store, proof)
                blobs = {item["sha256"] for item in impact["files"]} | proof["sources"] | proof["derivatives"]
                _delete_dossier(conn, identifier, {**plan, "jobs": plan["shared_jobs"], "kept_imports": []})
                separate_sources(conn, plan["separation"], proof["sizes"])
                check_no_live_reference(conn, blobs)
                audit(conn, SOURCE_ERASURE, None, {
                    "digests": sorted(proof["sources"] | {item["sha256"] for item in impact["files"]
                                                          if item["kind"] in {"source", "container"}}),
                    "page_digests": sorted(set(plan["page_digests"]) | proof["page_digests"]),
                    "retained_page_ids": preview["retained_page_ids"],
                    "rasterized_page_ids": preview["rasterized_page_ids"],
                })
                state = stage_purge(store, conn, path, records, blobs)
            pending = not finish_cleanup(store, path, records, state)
    except RegistryError as error:
        raise HTTPException(409, str(error)) from None
    except sqlite3.Error:
        raise HTTPException(503, "La purge a été interrompue. Redémarrez l’Atelier pour reprendre.") from None
    return {"status": "supprimé", "counts": impact["counts"], "cleanup_pending": pending,
            "archives_before_purge": "bloquées", **{key: preview[key] for key in
                ("retired_sources", "retained_page_ids", "rasterized_page_ids")}}


def _residual_scope(store, conn, record, referenced):
    source = load(record["data"])
    digests = source.get("digests") if isinstance(source, dict) else None
    report = {"id": record["id"], "assessment_id": record["entity"], "date": record["date"],
              "retired_sources": [], "retained_page_ids": [], "rasterized_page_ids": [],
              "preview_token": None, "blockers": []}
    blockers = report["blockers"]
    if not isinstance(digests, list) or not digests or any(not isinstance(digest, str) or not BLOB_ID.fullmatch(digest)
                                                           for digest in digests):
        blockers.append("Le reçu de dissociation ne donne pas des empreintes de source exploitables.")
        return report, None
    pending = {digest for digest in digests if digest in referenced or (store.blobs / digest).exists()}
    if not pending:
        return None, None
    report["retired_sources"] = sorted(pending)
    shared, containers = residual_roles(conn, report["retired_sources"])
    assessment = record["entity"]
    plan = None
    if assessment is not None and pending == (shared | containers) and not (shared & containers):
        plan = separation_plan(conn, [], shared, containers, residual_assessment=assessment)
    if plan is None:
        blockers.append("Le reçu et les fichiers actuels ne démontrent pas une partition attribuée dans une seule évaluation.")
    elif residual_history_conflict(conn, plan["kept"]):
        blockers.append("L’attribution ou la provenance historique d’une page voisine a changé.")
    if _active_file_writes(conn):
        blockers.append("Un traitement de fichiers est en cours. Actualisez après sa fin.")
    jobs = all_rows(conn, """SELECT id,target,state FROM job WHERE kind='import'
        AND json_extract(payload,'$.digest') IN (SELECT value FROM json_each(?)) ORDER BY id""",
                    (dump(report["retired_sources"]),))
    if any(job["target"] != assessment or job["state"] in ACTIVE_STATES for job in jobs):
        blockers.append("La source est liée à un traitement actif ou à une autre évaluation.")
    if not blockers:
        report["retained_page_ids"] = [page["id"] for page in plan["kept"]]
        report["rasterized_page_ids"] = [page["id"] for page in plan["raster"]]
        report["preview_token"] = hashlib.sha256(dump([record, plan, jobs]).encode()).hexdigest()
        plan["jobs"] = [job["id"] for job in jobs]
    return report, plan


def residual_sources(store):
    try:
        with store.transaction() as conn:
            rows = all_rows(conn, "SELECT id,entity,date,data FROM audit WHERE kind=? ORDER BY id", (SOURCE_DISSOCIATION,))
            referenced = _references(conn) if rows else set()
            return [report for row in rows if (report := _residual_scope(store, conn, row, referenced)[0]) is not None]
    except BackupError as error:
        raise HTTPException(409, str(error)) from None


def _confirmed_residual_scope(store, conn, identifier, confirmation):
    record = one(conn, "SELECT id,entity,date,data FROM audit WHERE id=? AND kind=?",
                 (identifier, SOURCE_DISSOCIATION), "Reçu de dissociation introuvable.")
    report, plan = _residual_scope(store, conn, record, _references(conn))
    if not report or not report["preview_token"] or not hmac.compare_digest(
            report["preview_token"], confirmation.preview_token):
        raise HTTPException(409, "Le périmètre est bloqué ou a changé. Actualisez l’aperçu et vérifiez la source.")
    return report, plan


def purge_residual_source(store, identifier, confirmation):
    path = registry_location(store.root)
    try:
        with store.transaction() as conn:
            _, initial = _confirmed_residual_scope(store, conn, identifier, confirmation)
        proof = verify_separation(store, initial)
        with registry_lock(path) as records:
            with store.transaction(write=True, secure_delete=True) as conn:
                report, plan = _confirmed_residual_scope(store, conn, identifier, confirmation)
                check_verified_stamps(store, proof)
                originals = set(plan["retired"]) | proof["sources"]
                blobs = originals | proof["derivatives"]
                job_ids = dump(plan["jobs"])
                conn.execute("DELETE FROM job_event WHERE job_id IN (SELECT value FROM json_each(?))", (job_ids,))
                conn.execute("DELETE FROM job WHERE id IN (SELECT value FROM json_each(?))", (job_ids,))
                separate_sources(conn, plan, proof["sizes"])
                check_no_live_reference(conn, blobs)
                audit(conn, SOURCE_ERASURE, report["assessment_id"], {
                    "digests": sorted(originals), "page_digests": sorted(proof["page_digests"]),
                    "retained_page_ids": report["retained_page_ids"],
                    "rasterized_page_ids": report["rasterized_page_ids"], "dissociation_id": identifier,
                })
                state = stage_purge(store, conn, path, records, blobs)
            pending = not finish_cleanup(store, path, records, state)
    except (BackupError, RegistryError) as error:
        raise HTTPException(409, str(error)) from None
    except sqlite3.Error:
        raise HTTPException(503, "La purge a été interrompue. Redémarrez l’Atelier pour reprendre.") from None
    return {"status": "supprimé", "retired_sources": report["retired_sources"],
            "cleanup_pending": pending, "archives_before_purge": "bloquées"}


def privacy_notice(policy):
    def duration(value):
        return f"{value} jour{'s' if value != 1 else ''}" if value else "à renseigner par l’établissement"

    label = "à renseigner par l’établissement"
    lines = [
        "Atelier de correction — information sur les données",
        "",
        f"Établissement — {policy.establishment or label}",
        f"Juridiction — {policy.jurisdiction or label}",
        f"Responsable de traitement — {policy.controller or label}",
        f"Contact pour l’exercice des droits — {policy.privacy_contact or label}",
        "",
        "Finalité",
        "Préparer et documenter la lecture, la correction et la restitution des évaluations. "
        "L’enseignant valide les lectures, les décisions de notation et les bilans.",
        "",
        "Données",
        "Identité scolaire, inscriptions, copies, transcriptions, points, annotations, instantanés et historique.",
        "",
        "Conservation",
        f"Dossiers actifs — {duration(policy.retention.active_days)}",
        f"Exports — {duration(policy.retention.exports_days)}",
        f"Sauvegardes — {duration(policy.retention.backups_days)}",
        "",
        "Traitements externes déclarés par l’établissement",
    ]
    lines.extend(f"{item.name} — {item.purpose}" + (f" — {item.location}" if item.location else "")
                 + (f" — {item.note}" if item.note else "") for item in policy.processors)
    if not policy.processors:
        lines.append("Registre local à renseigner selon les traitements réellement autorisés.")
    lines.extend(["", "Le responsable de traitement examine les demandes d’accès, de rectification ou de suppression. "
                  "Le fichier final destiné à la diffusion est relu avant remise."])
    if policy.notice.strip():
        lines.extend(["", "Informations de l’établissement", policy.notice.strip()])
    return "\n".join(lines) + "\n"


def _download(content, media_type, filename):
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "no-store"})


@router.get("/privacy/settings")
def get_privacy_settings(request: Request) -> PrivacySettings:
    with request.app.state.store.transaction() as conn:
        return settings_for(conn)


@router.put("/privacy/settings")
def put_privacy_settings(request: Request, settings: PrivacySettings) -> PrivacySettings:
    with request.app.state.store.transaction(write=True) as conn:
        return update_settings(conn, settings)


@router.get("/privacy/notice")
def download_notice(request: Request):
    with request.app.state.store.transaction() as conn:
        notice = privacy_notice(settings_for(conn))
    return _download(notice, "text/plain", "information-atelier.txt")


@router.get("/privacy/residual-sources")
def list_residual_sources(request: Request):
    return residual_sources(request.app.state.store)


@router.post("/privacy/residual-sources/{identifier}/purge")
def erase_residual_source(request: Request, identifier: int, confirmation: SharedPurgeConfirmation):
    return purge_residual_source(request.app.state.store, identifier, confirmation)


@router.get("/students/{identifier}/privacy/export")
def export_student_data(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        export = student_export(conn, identifier)
    return _download(dump(export) + "\n", "application/json", f"eleve-{identifier}-donnees.json")


@router.get("/students/{identifier}/privacy/impact")
def student_purge_impact(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        return purge_impact(conn, identifier)


@router.post("/students/{identifier}/privacy/purge")
def erase_student_data(request: Request, identifier: int, confirmation: PurgeConfirmation):
    return purge_dossier(request.app.state.store, identifier, confirmation)


@router.post("/students/{identifier}/privacy/dissociate")
def dissociate_student_data(request: Request, identifier: int, confirmation: DissociationConfirmation):
    return _remove_dossier(request.app.state.store, identifier, confirmation, dissociate=True)


@router.post("/students/{identifier}/privacy/purge-shared")
def erase_student_data_from_shared_batch(request: Request, identifier: int, confirmation: SharedPurgeConfirmation):
    return purge_shared_dossier(request.app.state.store, identifier, confirmation)
