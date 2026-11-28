"""Durable local preparation of private documents, under the normal worker lease."""

from contextlib import contextmanager
import fcntl
import hashlib
from pathlib import Path, PurePath
import shutil
import tempfile
import time
from uuid import uuid4

from fastapi import HTTPException

from . import pap
from .documents import DocumentError, PreparationInterrupted, prepare_upload
from .jobs import enqueue, transition
from .local_ocr import LocalOCRError, read_page
from .store import all_rows, dump, load, now, one


MAX_SOURCE_BYTES = 12 * 1024**2
TASK_SELECT = """SELECT t.reference AS id,t.job_id,t.workspace_id,t.candidate_id,t.document_id,
     t.document_reference,t.document_version,t.retired,j.kind,j.state,j.attempt,j.updated_at
     FROM pap_task t JOIN job j ON j.id=t.job_id"""
BLOCKING = {"running", "cancelling", "pausing"}


def metadata(raw, name, kind, provenance, candidate, document_date, review_date):
    name = PurePath((name or "").replace("\\", "/")).name
    if not raw.startswith(b"%PDF-") or len(raw) > MAX_SOURCE_BYTES:
        raise HTTPException(422, "Sélectionnez un PDF lisible de 12 Mio au plus.")
    if not provenance.strip() or len(name) > 240 or not name or any(ord(char) < 32 for char in name):
        raise HTTPException(422, "Vérifiez le nom et la provenance privée de la pièce.")
    if document_date and review_date and review_date < document_date:
        raise HTTPException(422, "Les dates indiquées dans la pièce doivent être revues.")
    return {"kind": kind, "digest": hashlib.sha256(raw).hexdigest(), "name": name, "provenance": provenance.strip(),
            "candidate_id": candidate, "document_date": document_date.isoformat() if document_date else None,
            "review_date": review_date.isoformat() if review_date else None}


def validate_scope(conn, workspace_id, candidate):
    one(conn, "SELECT id FROM workspace WHERE id=?", (workspace_id,))
    if candidate is not None:
        pap.student_in_workspace(conn, workspace_id, candidate)


@contextmanager
def processing_area(store, *, wait, check_pending=None):
    root = store.tmp / ".pap-processing"
    if not wait and not root.is_dir():
        yield None
        return
    root.mkdir(mode=0o700, exist_ok=True)
    with (root / ".lease").open("a") as lease:
        while True:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not wait:
                    yield None
                    return
                if check_pending is not None:
                    check_pending()
                time.sleep(.1)
        for orphan in root.glob("preparation-*"):
            if orphan.is_dir() and not orphan.is_symlink():
                shutil.rmtree(orphan)
        yield root


def recover_staging(store):
    with processing_area(store, wait=False):
        pass


@contextmanager
def prepare_document(store, raw, *, check_pending=None):
    with processing_area(store, wait=True, check_pending=check_pending) as root:
        with tempfile.TemporaryDirectory(prefix="preparation-", dir=root) as temporary:
            folder = Path(temporary)
            prepared = prepare_upload("document-prive.pdf", raw, folder, extract_text=True,
                                      private_workspace=True, restricted_layout=True,
                                      check_pending=check_pending)[0]
            if "error" in prepared or not prepared["pages"]:
                raise DocumentError("PDF restreint inexploitable.")
            yield folder, prepared


def insert_document(conn, workspace_id, raw, details, folder, prepared):
    validate_scope(conn, workspace_id, details["candidate_id"])
    reference = uuid4().hex
    identifier = one(conn, """INSERT INTO pap_document(reference,workspace_id,candidate_id,kind,digest,
        original,text_draft,name,provenance,document_date,review_date,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
        (reference, workspace_id, details["candidate_id"], details["kind"], details["digest"], raw,
         prepared["text_draft"], details["name"], details["provenance"], details["document_date"],
         details["review_date"], now()))["id"]
    conn.executemany("INSERT INTO pap_page VALUES(?,?,?,?,?)", (
        (identifier, page["index"], (folder / page["digest"]).read_bytes(), page["width"], page["height"])
        for page in prepared["pages"]
    ))
    # Remove named private staging before the successful commit allows a purge.
    shutil.rmtree(folder)
    return identifier, reference


def enqueue_task(conn, workspace_id, kind, candidate, *, raw=None, details=None, document=None):
    reference = uuid4().hex
    job = enqueue(conn, kind, None, {"local_task": reference})
    conn.execute("""INSERT INTO pap_task(job_id,reference,workspace_id,candidate_id,document_id,document_reference,
        document_version,page_number,original,input) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (job["id"], reference, workspace_id, candidate, document["internal_id"] if document else None,
         document["id"] if document else None, document["version"] if document else None,
         details["page"] if document else None, raw, dump(details) if details is not None else None))
    return job["id"]


def submitted_import(conn, workspace_id, details):
    existing = conn.execute("""SELECT t.job_id FROM pap_task t JOIN job j ON j.id=t.job_id
        LEFT JOIN pap_document d ON d.id=t.document_id
        WHERE t.workspace_id=? AND t.candidate_id IS ? AND t.retired=0 AND j.kind='pap_import'
          AND (
            (j.state IN ('queued','running','pausing','paused') AND t.input=?) OR
            (j.state='succeeded' AND d.kind=? AND d.digest=? AND d.name=? AND d.provenance=?
              AND d.document_date IS ? AND d.review_date IS ?)
          ) ORDER BY t.job_id DESC LIMIT 1""",
        (workspace_id, details["candidate_id"], dump(details), details["kind"], details["digest"], details["name"],
         details["provenance"], details["document_date"], details["review_date"])).fetchone()
    return existing["job_id"] if existing else None


def private_task(conn, workspace_id, reference):
    return one(conn, TASK_SELECT + " WHERE t.workspace_id=? AND t.reference=?", (workspace_id, reference),
               "Tâche privée introuvable dans cet espace.")


def present_task(conn, row, *, details=False):
    if row["retired"]:
        raise HTTPException(410, "La pièce liée à cette tâche a été retirée de ce contexte.")
    result = {key: row[key] for key in ("id", "kind", "state", "attempt", "updated_at")}
    if row["state"] == "succeeded":
        result["document_id"] = row["document_reference"]
        if row["kind"] == "pap_ocr" and details:
            current = pap.source_by_reference(conn, row["workspace_id"], row["document_reference"])
            if current["version"] != row["document_version"]:
                raise HTTPException(410, "Relancez l’OCR pour la version courante de la pièce.")
            draft = one(conn, "SELECT draft FROM pap_task WHERE job_id=?", (row["job_id"],))["draft"]
            result["regions"] = load(draft)
    return result


def task_by_job(conn, job_id):
    return one(conn, TASK_SELECT + " WHERE t.job_id=?", (job_id,), "Tâche privée introuvable.")


def tasks_for_student(conn, student_id):
    return all_rows(conn, TASK_SELECT + """ LEFT JOIN pap_document d ON d.id=t.document_id
        WHERE t.candidate_id=? OR d.student_id=? OR d.candidate_id=? ORDER BY t.job_id""",
                    (student_id, student_id, student_id))


def active_state(conn, job):
    row = conn.execute("SELECT state,attempt FROM job WHERE id=?", (job["id"],)).fetchone()
    return row["state"] if row and row["attempt"] == job["attempt"] else None


def require_active(conn, job):
    if active_state(conn, job) != "running":
        raise PreparationInterrupted()


def process_import(store, job, entry, check_pending):
    raw = entry["original"]
    details = load(entry["input"])
    if not raw or hashlib.sha256(raw).hexdigest() != details["digest"]:
        raise DocumentError("Pièce privée incohérente.")
    with prepare_document(store, raw, check_pending=check_pending) as (folder, prepared):
        with store.transaction(write=True, secure_delete=True) as conn:
            require_active(conn, job)
            identifier, reference = insert_document(conn, entry["workspace_id"], raw, details, folder, prepared)
            conn.execute("UPDATE pap_task SET document_id=?,document_reference=? WHERE job_id=?",
                         (identifier, reference, job["id"]))
            transition(conn, job["id"], "succeeded")


def ocr_document(conn, entry):
    source = pap.source_by_reference(conn, entry["workspace_id"], entry["document_reference"])
    if source["version"] != entry["document_version"]:
        raise DocumentError("La version de la pièce a changé.")
    return source


def process_ocr(store, job, entry, check_pending):
    page_number = load(entry["input"])["page"]
    with store.transaction() as conn:
        require_active(conn, job)
        source = ocr_document(conn, entry)
        page = one(conn, """SELECT jpeg,width,height FROM pap_page WHERE document_id=? AND number=?""",
                   (source["internal_id"], page_number))
    check_pending()
    regions = read_page(page["jpeg"], page_number, (page["width"], page["height"]), None)
    with store.transaction(write=True, secure_delete=True) as conn:
        require_active(conn, job)
        ocr_document(conn, entry)
        conn.execute("UPDATE pap_task SET draft=? WHERE job_id=?", (dump(regions), job["id"]))
        transition(conn, job["id"], "succeeded")


def process_pap(store, job):
    def check_pending():
        with store.transaction() as conn:
            require_active(conn, job)

    try:
        with store.transaction() as conn:
            require_active(conn, job)
            entry = one(conn, "SELECT * FROM pap_task WHERE job_id=?", (job["id"],))
            if entry["retired"]:
                raise DocumentError("Le lien de la pièce privée a changé.")
        if job["kind"] == "pap_import":
            process_import(store, job, entry, check_pending)
        else:
            process_ocr(store, job, entry, check_pending)
    except (PreparationInterrupted, DocumentError, LocalOCRError, HTTPException, OSError, ValueError):
        with store.transaction(write=True, secure_delete=True) as conn:
            state = active_state(conn, job)
            if state == "cancelling":
                transition(conn, job["id"], "cancelled")
            elif state == "pausing":
                transition(conn, job["id"], "paused")
            elif state == "running":
                transition(conn, job["id"], "failed", error="Le traitement local de la pièce privée n’a pas abouti.")
