"""Workspace-local review and confirmation of prepared documents before import."""

from fastapi import APIRouter, HTTPException, Query, Request

from . import prepared_manifest as manifest
from .copies import current, current_copy_work
from .documents import DocumentError
from .jobs import job_public
from .pap import latest_application
from .prepared_routes import Approved, Selection, authorize, available, destination, enqueue_delivery, proposal, read_intake
from .store import all_rows, now, one

router = APIRouter(prefix="/imports/prepared")
ACTIVE_TASKS = {"queued", "running", "pausing", "paused", "cancelling"}


def overview(conn, root, workspace):
    summary = one(conn, """SELECT
        (SELECT count(*) FROM student WHERE workspace_id=:workspace) AS students,
        (SELECT count(*) FROM enrollment e JOIN school_group g ON g.id=e.group_id
         WHERE g.workspace_id=:workspace) AS inscriptions""", {"workspace": workspace})
    summary.update(dict.fromkeys(("sources", "source_pages", "pdf_files", "copies", "pages", "prepared", "exceptions", "assigned",
                                  "awaiting_import", "processing", "imported", "reading_pending", "correction_pending", "validated",
                                  "pap_confirmed"), 0))
    if root is None:
        return {"configured": False, "lots": [], "summary": summary}
    try:
        delivery = manifest.delivery(root.metadata)
    except (OSError, DocumentError):
        raise HTTPException(409, "Le catalogue de remise est indisponible.") from None
    registered = all_rows(conn, """SELECT p.lot_id,p.namespace,p.external_id,s.student_id,s.final_id,s.id AS copy_id,
                      p.assessment_id
        FROM prepared_copy p LEFT JOIN submission s ON s.id=p.copy_id WHERE p.workspace_id=?""", (workspace,))
    lookup = {(row["lot_id"], row["namespace"], row["external_id"]): row for row in registered}
    reviews = all_rows(conn, """SELECT r.id,r.lot_id,r.assessment_id,r.token,r.expected_count
        FROM reception_review r WHERE workspace_id=? AND job_id IS NULL AND retired=0""", (workspace,))
    open_reviews = {row["lot_id"]: row for row in reviews}
    in_progress = {row["lot_id"]: row["count"] for row in all_rows(conn, """
        SELECT r.lot_id,count(p.review_id) AS count FROM reception_review r
        JOIN job j ON r.job_id=j.id JOIN reception_review_pick p ON p.review_id=r.id
        WHERE r.workspace_id=? AND r.retired=0 AND j.state IN ('queued','running','pausing','paused','cancelling')
        GROUP BY r.lot_id""", (workspace,))}
    pending = {}
    for row in reviews:
        selection = saved_selection(conn, workspace, row)
        if selection is None:
            continue
        try:
            quote = proposal(conn, root, row["lot_id"], selection)
        except HTTPException:
            continue
        if quote["token"] == row["token"]:
            pending[row["lot_id"]] = len(selection.copies)
    lots, source_paths, derivative_paths = [], {}, set()
    for link in delivery.lots:
        identifier = link.lot_id
        try:
            lot, _, base = available(root, identifier)
        except HTTPException:
            lots.append({"id": identifier, "version": link.version_manifeste, "unavailable": True})
            continue
        copies = [lookup.get((identifier, lot.espace_noms, item.copy_id), {}) for item in lot.copies]
        source_paths.update({base / item.chemin_relatif: item.nombre_pages for item in lot.sources})
        derivative_paths.update(base / item.chemin_relatif for item in lot.copies)
        imported = [row for row in copies if row.get("copy_id")]
        work = [current_copy_work(current(conn, row["copy_id"], history=False)["copy"])
                for row in imported if row["final_id"] is None]
        totals = {
            "sources": len(lot.sources), "copies": len(copies), "pages": sum(item.nombre_pages for item in lot.copies),
            "source_pages": sum(item.nombre_pages for item in lot.sources),
            "prepared": sum(item.etat == "pret" for item in lot.copies),
            "exceptions": sum((row.get("copy_id") and row.get("student_id") is None) or
                              (not row.get("copy_id") and (item.etat != "pret" or item.affectation.etat == "a_revoir"))
                              for row, item in zip(copies, lot.copies, strict=True)),
            "assigned": sum(row.get("student_id") is not None for row in copies),
            "imported": len(imported),
            "reading_pending": work.count("reading_pending"),
            "correction_pending": work.count("correction_pending"),
            "validated": sum(row.get("final_id") is not None for row in copies),
            "awaiting_import": pending.get(identifier, 0),
            "processing": in_progress.get(identifier, 0),
            "pap_confirmed": sum((pap_status(conn, workspace, row["assessment_id"], row["student_id"]) or {})
                                 .get("status") == "confirmed" for row in imported),
        }
        for key, value in totals.items():
            summary[key] += value
        lots.append({"id": identifier, "version": lot.version_manifeste, "group": lot.groupe_propose,
                     "evaluation": lot.evaluation_proposee.get("intitule"), "variant": lot.evaluation_proposee.get("variante"),
                     "year": lot.annee_scolaire, "stale_review": identifier in open_reviews and identifier not in pending,
                     **totals})
    summary["sources"] = len(source_paths)
    summary["source_pages"] = sum(source_paths.values())
    summary["pdf_files"] = len(derivative_paths)
    return {"configured": True, "lots": lots, "summary": summary}


def pap_status(conn, workspace, assessment, student):
    if student is None:
        return None
    application = latest_application(conn, assessment, student)
    if application["version"]:
        return {"status": application.get("status", "applied"), "version": application["version"]}
    exists = conn.execute("SELECT 1 FROM pap_document WHERE workspace_id=? AND (student_id=? OR candidate_id=?)",
                          (workspace, student, student)).fetchone()
    return {"status": "to_review" if exists else "not_supplied", "version": None}


def report_copies(conn, workspace, lot, known, assessment):
    roster = {}
    if assessment is not None:
        destination(conn, workspace, assessment)
        for row in all_rows(conn, """SELECT r.student_id, json_extract(r.identity,'$.student_id') AS code,
                EXISTS(SELECT 1 FROM submission s
                       WHERE s.assessment_id=r.assessment_id AND s.student_id=r.student_id AND s.attempt=1) as assigned_copy
                FROM roster r WHERE r.assessment_id=? ORDER BY r.student_id""", (assessment,)):
            if row["code"]:
                match = {"student_id": row["student_id"], "assigned_copy": row["assigned_copy"],
                         "pap": pap_status(conn, workspace, assessment, row["student_id"])}
                roster.setdefault(row["code"], []).append(match)
    output = []
    for item in lot.copies:
        identity = item.affectation
        proposed = identity.student_id_confirme or identity.student_id_propose
        record = known.get(item.copy_id, {})
        imported = record.get("copy_id")
        copy = current(conn, imported, history=False)["copy"] if imported else None
        output.append({
            "id": item.copy_id, "state": item.etat, "pages": item.nombre_pages, "omissions": len(item.zones_non_incluses),
            "decisions": item.decisions, "proposed": proposed, "identity_state": identity.etat, "recorded": bool(record),
            "copy_id": imported, "assessment_id": record.get("assessment_id"), "source_list": identity.roster_id,
            "roster_line": identity.ligne_donnees, "provenance": [page.model_dump() for page in item.pages_ordonnees],
            "excluded": [zone.model_dump() for zone in item.zones_non_incluses], "identifier_matches": roster.get(proposed, []),
            "assigned": copy["student_id"] is not None if copy else False,
            "pedagogical_state": copy["pedagogical_state"] if copy else None,
            "workflow": current_copy_work(copy) if copy else None,
            "pap": pap_status(conn, workspace, record["assessment_id"], copy["student_id"]) if copy else None,
        })
    return output


def saved_selection(conn, workspace, review):
    saved = all_rows(conn, """SELECT copy_external AS copy_id,student_id AS student,duplicate_reason
          FROM reception_review_pick WHERE review_id=? ORDER BY position""", (review["id"],))
    if len(saved) == review["expected_count"]:
        return Selection(workspace=workspace, assessment=review["assessment_id"], copies=saved)
    return None


def review_row(conn, workspace, identifier, review_id=None):
    return conn.execute("""SELECT * FROM reception_review WHERE workspace_id=? AND lot_id=? AND retired=0
          AND (? IS NULL OR id=?) ORDER BY job_id IS NULL DESC,id DESC LIMIT 1""",
                        (workspace, identifier, review_id, review_id)).fetchone()


def review_public(conn, root, workspace, saved):
    if saved is None:
        return None
    selection = saved_selection(conn, workspace, saved)
    info = None
    state = "confirmed"
    job = None
    if saved["job_id"] is not None:
        job = job_public(one(conn, "SELECT * FROM job WHERE id=?", (saved["job_id"],)))
        state = "submitted"
    elif selection is not None:
        try:
            info = proposal(conn, root, saved["lot_id"], selection)
        except HTTPException:
            pass
    if job is None and (info is None or info["token"] != saved["token"]):
        info = None
        state = "stale"
    return {"id": saved["id"], "assessment": saved["assessment_id"], "created_at": saved["created_at"],
            "state": state, "summary": info, "job": job,
            "picks": [pick.model_dump() for pick in selection.copies] if selection else []}


@router.get("/{identifier}/review")
def read_review(request: Request, identifier: manifest.Identifier, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    root = read_intake(request)
    with request.app.state.store.transaction() as conn:
        return review_public(conn, root, workspace, review_row(conn, workspace, identifier))


@router.post("/{identifier}/review", status_code=201)
def confirm_review(request: Request, identifier: manifest.Identifier, payload: Approved):
    authorize(request, payload.workspace)
    if any(pick.student is None for pick in payload.copies):
        raise HTTPException(422, "Choisissez une identité examinée pour chaque copie à confirmer.")
    root = read_intake(request)
    selection = Selection.model_validate(payload.model_dump(exclude={"token"}))
    with request.app.state.store.transaction(write=True) as conn:
        replay = conn.execute("""SELECT * FROM reception_review
            WHERE workspace_id=? AND lot_id=? AND token=? AND retired=0 ORDER BY id DESC LIMIT 1""",
            (payload.workspace, identifier, payload.token)).fetchone()
        if replay is not None:
            if selection != saved_selection(conn, payload.workspace, replay):
                raise HTTPException(409, "Cet aperçu correspond à une autre sélection.")
            return review_public(conn, root, payload.workspace, replay)
        previous = review_row(conn, payload.workspace, identifier)
        if previous and previous["job_id"] is None:
            raise HTTPException(409, "Une sélection est déjà confirmée. Modifiez-la explicitement avant de la remplacer.")
        quote = proposal(conn, root, identifier, selection)
        if quote["token"] != payload.token:
            raise HTTPException(409, "La remise, la liste d’évaluation ou les choix ont changé. Vérifiez à nouveau la sélection.")
        saved = one(conn, """INSERT INTO reception_review(workspace_id,lot_id,assessment_id,token,expected_count,author,created_at)
                    VALUES (?,?,?,?,?,?,?) RETURNING *""",
                    (payload.workspace, identifier, payload.assessment, payload.token, len(payload.copies),
                     request.app.state.review_actor, now()))
        conn.executemany("INSERT INTO reception_review_pick VALUES (?,?,?,?,?)",
                         [(saved["id"], pick.copy_id, pick.student, pick.duplicate_reason, position)
                          for position, pick in enumerate(payload.copies)])
        return review_public(conn, root, payload.workspace, saved)


@router.post("/{identifier}/review/{review_id}/import", status_code=202)
def import_review(request: Request, identifier: manifest.Identifier, review_id: int, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    root = read_intake(request)
    with request.app.state.store.transaction(write=True) as conn:
        saved = review_row(conn, workspace, identifier, review_id)
        if saved is None:
            raise HTTPException(404, "Sélection confirmée introuvable.")
        if saved["job_id"] is not None:
            return job_public(one(conn, "SELECT * FROM job WHERE id=?", (saved["job_id"],)))
        selection = saved_selection(conn, workspace, saved)
        quote = proposal(conn, root, identifier, selection) if selection is not None else None
        if quote is None or quote["token"] != saved["token"]:
            raise HTTPException(409, "La sélection confirmée a changé. Réexaminez les affectations avant l’import.")
        job = enqueue_delivery(conn, identifier, selection, quote)
        conn.execute("UPDATE reception_review SET job_id=? WHERE id=?", (job["id"], review_id))
        return job


@router.delete("/{identifier}/review/{review_id}", status_code=204)
def retire_review(request: Request, identifier: manifest.Identifier, review_id: int, workspace: int = Query(ge=1)):
    authorize(request, workspace)
    with request.app.state.store.transaction(write=True) as conn:
        saved = review_row(conn, workspace, identifier, review_id)
        if saved is None:
            return
        if saved["job_id"] is not None:
            state = one(conn, "SELECT state FROM job WHERE id=?", (saved["job_id"],))["state"]
            if state in ACTIVE_TASKS:
                raise HTTPException(409, "Ce lot est en cours. Annulez le traitement avant de modifier la sélection.")
        conn.execute("UPDATE reception_review SET retired=1 WHERE id=?", (review_id,))
        conn.execute("DELETE FROM reception_review_pick WHERE review_id=?", (review_id,))
