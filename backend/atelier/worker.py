import fcntl
import logging
import re
import signal
import threading
import time

from fastapi import HTTPException

from . import plan_trial
from .api_pricing import api_cost
from .assessment_zip import maintain_assessment_zips, process_export
from .assistance import apply_analysis, qualify, run_inference, still_current
from .backup import BackupError
from .backup_tasks import BACKUP_TASKS, process_backup, recover_backup_tasks, schedule_backup
from .copies import get_copy
from .documents import DocumentError, PreparationInterrupted, prepare_upload, store_blob
from .local_ocr import LocalOCRError, read_page
from .grading import validated_code
from .jobs import LEASE_SECONDS, MAX_ATTEMPTS, can_send, claim, dollars, micro, recover, transition
from .pap_jobs import process_pap, recover_staging as recover_pap_staging
from .providers import ProviderError, _usage
from .publication import publication, publish, recover_publications
from .sandbox import check_math, run_python
from .store import Store, audit, dump, load, location, now, one

log = logging.getLogger(__name__)


def apply_import(conn, identifier, records, kind):
    imported, errors, duplicates, page_ids = [], [], [], []
    for record in records:
        if "error" in record:
            errors.append({"name": record["name"], "error": record["error"]})
            continue
        inserted = conn.execute("""INSERT INTO source_file(assessment_id,kind,name,digest,container_digest,byte_count,text_draft)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(assessment_id,kind,digest) DO NOTHING RETURNING id""",
                                (identifier, kind, record["name"], record["digest"], record.get("container_digest"),
                                 record.get("size"), record.get("text_draft", ""))).fetchone()
        if not inserted:
            duplicates.append({"file": record["name"], "kind": "file"})
            continue
        imported.append(inserted["id"])
        for position, page in enumerate(record["pages"], 1):
            matching = conn.execute("""SELECT p.id FROM source_page p JOIN source_file f ON f.id=p.file_id
                WHERE p.digest=? AND f.assessment_id=? AND f.kind=? LIMIT 1""",
                                    (page["digest"], identifier, kind)).fetchone()
            row = one(conn, """INSERT INTO source_page(file_id,number,digest,thumbnail,width,height,rotation,source_rotation,blank,dark_fraction)
                VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                      (inserted["id"], position, page["digest"], page.get("thumbnail"), page["width"], page["height"],
                       page["rotation"], page.get("source_rotation", 0), page["blank"], page.get("dark_fraction")))
            page_ids.append(row["id"])
            if matching:
                duplicates.append({"file": record["name"], "kind": "page", "page_id": row["id"],
                                   "matches": matching["id"]})
    return {"file_ids": imported, "page_ids": page_ids, "duplicates": duplicates, "errors": errors}


def apply_reference_import(conn, identifier, records, kind):
    from .copies import get_assessment, get_copy, invalidate, persist
    from .store import dump
    result = apply_import(conn, identifier, records, kind)
    if kind == "scan" or not result["file_ids"]:
        return result
    assessment = get_assessment(conn, identifier)
    if assessment.get("structured_rubric"):
        # La pièce rejoint le dossier de travail et laisse intactes les références confirmées.
        return result
    assessment["version"] += 1
    conn.execute("UPDATE assessment SET version=? WHERE id=?", (assessment["version"], identifier))
    conn.execute("INSERT INTO assessment_revision VALUES (?,?,?)", (identifier, assessment["version"], dump(assessment)))
    keys = {item["id"] for item in assessment["rubric"]}
    for row in conn.execute("SELECT id FROM submission WHERE assessment_id=?", (identifier,)).fetchall():
        copy = get_copy(conn, row["id"])
        invalidate(copy, keys)
        persist(conn, copy, "document de référence importé")
    return result


def heartbeat(store, identifier, stop):
    while not stop.wait(6):
        try:
            with store.transaction(write=True) as conn:
                conn.execute("""UPDATE job SET lease=? WHERE id=? AND state IN ('running','cancelling','pausing')""",
                             (time.time() + LEASE_SECONDS, identifier))
                conn.execute("""INSERT INTO settings(key,value) VALUES ('worker_heartbeat',?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(time.time()),))
        except Exception as error:
            log.warning("Battement de vie indisponible (%s)", type(error).__name__)


def record_provider_attempt(conn, job, result=None, *, error=None, application=None, business="non appliquée",
                            late=False):
    result = error.details if error is not None else result or {}
    if error is None and not result:
        return
    def identifier(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,180}", value) else None

    safe_tokens = _usage(result.get("usage") if error is None else error.usage)
    entry = load(job["payload"])
    tier = identifier(result.get("service_tier"))
    pricing = entry.get("pricing") or {}
    calculated = api_cost(pricing, safe_tokens, reported_model=result.get("model"), service_tier=tier)
    if application:
        business = "validée" if application.get("applied") else "obsolète avant application"
    if (result.get("qualification") or result.get("pedagogical_validated") is True) and business == "non appliquée":
        business = "validée sur le test de capacité"
    receipt = {"date": result.get("received_at") or now(), "attempt": job["attempt"],
               "provider": job["provider"], "model": identifier(result.get("model")) or job["model"],
               "request_id": identifier(result.get("request_id") if error is None else error.request_id),
               "response_id": identifier(result.get("response_id")),
               "http_status": result.get("http_status") if error is None else error.http_status,
               "status": error.code if error else result.get("terminal_status", "non attesté"),
               "schema_validation": "validée" if result.get("schema_validated") else "non aboutie",
               "business_validation": business, "consumption": safe_tokens or None,
               "cost_estimate": pricing.get("cost_usd"), "pricing_version": pricing.get("pricing_version"),
               "local_reserved_estimate": dollars(job["estimate"]), "billed_cost": None, "account_balance": None,
               "service_tier": tier, "calculated_cost_usd": calculated, "late": late,
               "sent": bool(late or job["sent"]),
               "consumption_unknown": bool((late or job["sent"]) and not safe_tokens
                                           and (error is None or error.consumption_unknown
                                                or error.code == "outcome_unknown"))}
    if entry.get("plan_trial"):
        marker = conn.execute("""SELECT data FROM audit WHERE kind='plan_trial_attempt_started'
                                 AND entity=? ORDER BY id DESC LIMIT 1""", (job["id"],)).fetchone()
        receipt["plan_trial_attempt"] = load(marker["data"])["attempt_number"] if marker else None
        receipt["billing_basis"] = "forfait inclus attesté"
    audit(conn, "provider_attempt", job["id"], receipt)
    return receipt


def attempt_charge(job, receipt, *, billed):
    calculated = receipt and receipt["calculated_cost_usd"]
    return micro(calculated) if calculated is not None else job["estimate"] if billed else 0


def record_late_attempt(conn, active, job, result=None, *, error=None):
    if (active["state"] != "outcome_unknown" or active["attempt"] != job["attempt"]
            or active["provider"] != "openai" or active["result"] or (not result and error is None)):
        return
    receipt = record_provider_attempt(conn, active, result, error=error, business="réponse tardive conservée sans application",
                                      late=True)
    terminal = not error or (error.code != "outcome_unknown" and not error.consumption_unknown)
    evidence = {"calculated_cost_usd": receipt["calculated_cost_usd"], "late_response": True if terminal else None,
                "response_id": receipt["response_id"], "request_id": receipt["request_id"], "model": receipt["model"],
                "service_tier": receipt["service_tier"]}
    charge = attempt_charge(active, receipt, billed=bool(active["charged"]))
    conn.execute("UPDATE job SET result=?,usage=?,charged=?,updated_at=? WHERE id=?", (
        dump(evidence), dump(receipt["consumption"]) if receipt["consumption"] is not None else None,
        charge, now(), job["id"]))


def process_import(store, job, entry):
    from .privacy import validate_import_against_purge

    identifier = job["id"]
    last_progress = None

    def check_pending():
        with store.transaction() as conn:
            if one(conn, "SELECT state FROM job WHERE id=?", (identifier,))["state"] != "running":
                raise PreparationInterrupted()

    def report_progress(sample):
        nonlocal last_progress
        if sample == last_progress:
            return
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE job SET result=? WHERE id=? AND state='running'",
                         (dump({"preparation": sample}), identifier))
        last_progress = sample

    try:
        with publication(store, f"import-{identifier}") as staging:
            records = prepare_upload(entry["name"], (store.blobs / entry["digest"]).read_bytes(), staging,
                                     extract_text=entry["document_kind"] != "scan",
                                     check_pending=check_pending, report_progress=report_progress)
            with store.transaction(write=True) as conn:
                if one(conn, "SELECT state FROM job WHERE id=?", (identifier,))["state"] != "running":
                    raise PreparationInterrupted()
                validate_import_against_purge(conn, job["target"], records, entry["document_kind"])
                publish(store.blobs, staging)
                result = apply_reference_import(conn, job["target"], records, entry["document_kind"])
                transition(conn, identifier, "awaiting_review" if result["errors"] or result["duplicates"] else "succeeded",
                           result=result)
    except PreparationInterrupted:
        with store.transaction(write=True) as conn:
            active = one(conn, "SELECT state,result FROM job WHERE id=?", (identifier,))
            if active["state"] == "cancelling":
                transition(conn, identifier, "cancelled")
            elif active["state"] == "pausing":
                transition(conn, identifier, "paused", result=load(active["result"]) if active["result"] else None)


def acknowledge_control(conn, identifier, *, before_send_only=False, preparing_attempt=None):
    active = one(conn, "SELECT state,sent,result,kind,attempt FROM job WHERE id=?", (identifier,))
    if preparing_attempt is not None and (active["sent"] or active["attempt"] != preparing_attempt):
        return True
    if before_send_only and active["sent"]:
        return False
    if active["state"] == "cancelling":
        transition(conn, identifier, "cancelled")
    elif active["state"] == "pausing":
        progress = load(active["result"]) if active["kind"] in {"import", "assessment_zip", "copy_pdf"} and active["result"] else None
        transition(conn, identifier, "paused", result=progress)
    return active["state"] != "running"


def process(store, job):
    identifier = job["id"]
    entry = load(job["payload"])
    stop = threading.Event()
    keeper = threading.Thread(target=heartbeat, args=(store, identifier, stop), daemon=True)
    keeper.start()
    provider_result = None
    sent_here = False
    preparing_attempt = job["attempt"] if job["provider"] else None
    circuit_job = job["kind"] in {"circuit_verify_blind", "circuit_verify_qualification"}

    def check_pending():
        with store.transaction() as conn:
            if one(conn, "SELECT state FROM job WHERE id=?", (identifier,))["state"] != "running":
                raise PreparationInterrupted()

    try:
        with store.transaction(write=True) as conn:
            if acknowledge_control(conn, identifier, preparing_attempt=preparing_attempt):
                return
        if job["kind"] == "import":
            process_import(store, job, entry)
        elif job["kind"] == "prepared_import":
            from .prepared_worker import process_prepared_import
            process_prepared_import(store, job, entry, check_pending, apply_import=apply_import)
        elif job["kind"] in {"pap_import", "pap_ocr"}:
            process_pap(store, job)
        elif job["kind"] == "identity_detect":
            from .identity_routes import prepare_identity
            prepare_identity(store, job["target"], entry["page_id"], entry["version"], entry["author"],
                             job=job, basis=entry["basis"])
        elif job["kind"] in {"assessment_zip", "copy_pdf"}:
            process_export(store, job, entry, check_pending)
        elif job["kind"] in BACKUP_TASKS:
            process_backup(store, job, entry)
        elif job["kind"] == "image_variant":
            from .image_variants import prepare_variant
            geometry = prepare_variant((store.blobs / entry["digest"]).read_bytes(), **entry["parameters"])
            image = geometry.pop("jpeg")
            with publication(store, f"variant-{identifier}") as staged:
                digest = store_blob(staged, image)
                with store.transaction(write=True) as conn:
                    if acknowledge_control(conn, identifier):
                        return
                    parameters = dump(entry["parameters"])
                    previous = conn.execute("""SELECT id, digest, geometry FROM image_transform
                        WHERE page_id=? AND parameters=?""", (job["target"], parameters)).fetchone()
                    if previous:
                        variant_id = previous["id"]
                        geometry = load(previous["geometry"])
                    else:
                        publish(store.blobs, staged)
                        variant_id = one(conn, """INSERT INTO image_transform(page_id,digest,parameters,geometry,created_at)
                            VALUES (?,?,?,?,?) RETURNING id""",
                            (job["target"], digest, parameters, dump(geometry), now()))["id"]
                    transition(conn, identifier, "succeeded", result={"variant_id": variant_id, "geometry": geometry})
        elif job["kind"] == "read_local":
            from .copies import page_record
            with store.transaction() as conn:
                page = page_record(conn, entry["page_id"])
            planned = entry["plan"]
            questions = planned["payload"]["question_ids"]
            regions = read_page((store.blobs / page["digest"]).read_bytes(), page["id"],
                                (page["width"], page["height"]), questions[0] if len(questions) == 1 else None)
            with store.transaction(write=True) as conn:
                if acknowledge_control(conn, identifier):
                    return
                result = apply_analysis(conn, {**job, "kind": "read"}, {"regions": regions})
                transition(conn, identifier, "awaiting_review", result={"application": result, "engine": "Tesseract"})
        elif job["kind"] in {"python_check", "math_check"}:
            if job["kind"] == "python_check":
                with store.transaction() as conn:
                    copy = get_copy(conn, job["target"])
                    if validated_code(copy, entry["region_id"]) != entry["code"]:
                        raise HTTPException(409, "La lecture Python a changé depuis la demande. Relancez une version validée.")
                tested = run_python(entry.get("repair", entry["code"]), entry["cases"], check_pending=check_pending)
                result = {**tested, "copy_version": entry["copy_version"], "region_id": entry["region_id"],
                          "code_role": "repair" if "repair" in entry else "reading",
                          "reading_sha256": entry.get("reading_sha256", tested.get("code_sha256"))}
            else:
                result = check_math(entry["left"], entry["right"], entry["assumptions"])
            with store.transaction(write=True) as conn:
                if acknowledge_control(conn, identifier):
                    return
                if job["kind"] == "python_check":
                    current_copy = get_copy(conn, job["target"])
                    if validated_code(current_copy, entry["region_id"]) != entry["code"]:
                        transition(conn, identifier, "failed", result=result,
                                   error="Résultat historique obsolète : la lecture Python a changé pendant le test.")
                        return
                transition(conn, identifier, "succeeded", result=result)
        else:
            summary_kind = job["kind"] in {"student_summary", "qualify_student_summary"}
            if circuit_job:
                from . import circuit_verification

            def current_scope(conn):
                if circuit_job:
                    return circuit_verification.current_scope(store, conn, entry)
                if summary_kind:
                    from .student_summaries import is_current

                    return is_current(store, conn, job, entry)
                return job["kind"].startswith("qualify_") or still_current(store, conn, job["target"], entry["plan"])

            def transaction_envoi():
                if circuit_job and entry["copy"] is not None:
                    return circuit_verification.transaction_verification(store, entry["assessment_id"], write=True)
                return store.transaction(write=True)

            def before_send():
                nonlocal sent_here
                with transaction_envoi() as conn:
                    active = one(conn, "SELECT * FROM job WHERE id=?", (identifier,))
                    if active["state"] != "running" or active["attempt"] != job["attempt"] or active["sent"]:
                        return False
                    if not can_send(conn, active):
                        transition(conn, identifier, "paused", error="Le plafond ne couvre plus toutes les réservations en cours.")
                        return False
                    if not current_scope(conn):
                        raise HTTPException(409, "Les entrées ont changé avant l’envoi. Préparez une nouvelle analyse.")
                    if entry.get("plan_trial"):
                        plan_trial.consume(conn, active, entry, store.blobs)
                    conn.execute("UPDATE job SET sent=1 WHERE id=?", (identifier,))
                    if active["provider"] == "openai":
                        audit(conn, "api_send", identifier, {"attempt": active["attempt"], "model": active["model"]})
                sent_here = True
                return True

            if summary_kind or not job["kind"].startswith("qualify_"):
                with transaction_envoi() as conn:
                    if acknowledge_control(conn, identifier, preparing_attempt=preparing_attempt):
                        return
                    if not current_scope(conn):
                        transition(conn, identifier, "failed", error="Les entrées ont changé. Préparez une nouvelle analyse.")
                        return
            if circuit_job:
                provider_result = circuit_verification.inference(store, job, entry, before_send)
            elif entry.get("api_qualification_run"):
                from .api_qualification_fixtures import fixture_manifest, require_reviewed_read, run_fixture

                if entry["fixture_manifest"] != fixture_manifest(entry["fixture"], entry["kind"]):
                    raise HTTPException(409, "Les témoins de qualification ont changé. Préparez un nouvel essai.")
                if entry["kind"] == "grade" and entry.get("qualification_campaign") != "structured":
                    with store.transaction() as conn:
                        require_reviewed_read(conn, entry)
                provider_result = run_fixture(store, job, entry["identity"], entry["fixture"], before_request=before_send)
            elif summary_kind:
                provider_result = run_inference(store, {**job, "kind": "student_summary"}, entry["plan"], before_send)
            elif job["kind"].startswith("qualify_"):
                provider_result = qualify(store, job, entry["identity"]) if before_send() else None
            else:
                provider_result = run_inference(store, job, entry["plan"], before_send)
            with transaction_envoi() as conn:
                active = one(conn, "SELECT * FROM job WHERE id=?", (identifier,))
                state = active["state"]
                if active["sent"] and not sent_here:
                    return
                if active["attempt"] != job["attempt"] or state not in {"running", "cancelling", "pausing"}:
                    record_late_attempt(conn, active, job, provider_result)
                    return
                if provider_result is None:
                    if not acknowledge_control(conn, identifier):
                        transition(conn, identifier, "paused")
                    return
                applied = None
                circuit_result = None
                if state != "cancelling":
                    if circuit_job:
                        circuit_result = circuit_verification.apply_result(store, conn, job, entry, provider_result)
                    elif summary_kind:
                        from .student_summaries import apply_result

                        applied = apply_result(store, conn, job, entry, provider_result)
                    elif not job["kind"].startswith("qualify_"):
                        applied = apply_analysis(conn, job, provider_result["result"])
                receipt = record_provider_attempt(conn, active, provider_result, application=applied,
                                                  business="validée" if circuit_result else "non appliquée")
                outcome = "cancelled" if state == "cancelling" else (
                    "awaiting_review" if applied and applied["applied"] else "succeeded")
                if summary_kind and applied and not applied["applied"]:
                    outcome = "failed"
                stored = (circuit_result or {}) if circuit_job else {**provider_result, "manifest": entry, "application": applied}
                transition(conn, identifier, outcome, result={**stored, "calculated_cost_usd": receipt["calculated_cost_usd"]},
                           error="Les observations ont changé pendant la rédaction." if outcome == "failed" else None,
                           usage=provider_result["usage"], charge=attempt_charge(active, receipt, billed=True))
                if entry.get("api_qualification_run") and outcome == "succeeded":
                    from .api_qualification import mark_capabilities

                    mark_capabilities(conn, store, entry)
    except ProviderError as error:
        with store.transaction(write=True) as conn:
            current_job = one(conn, "SELECT * FROM job WHERE id=?", (identifier,))
            state = current_job["state"]
            if current_job["sent"] and not sent_here:
                return
            if current_job["attempt"] != job["attempt"] or state not in {"running", "cancelling", "pausing"}:
                record_late_attempt(conn, current_job, job, error=error)
                return
            if acknowledge_control(conn, identifier, before_send_only=True):
                return
            bounded = bool(entry.get("single_send"))
            retry = (state == "running" and not bounded and not entry.get("plan_trial") and not error.details.get("raw_output")
                     and error.code in {"rate_limit", "offline"}
                     and job["attempt"] < MAX_ATTEMPTS)
            uncertain = error.code == "outcome_unknown"
            outcome = "outcome_unknown" if uncertain else "cancelled" if state == "cancelling" else (
                "paused" if state == "pausing" or not bounded and not entry.get("plan_trial")
                and error.code in {"quota", "offline", "auth"} and not retry
                else "queued" if retry else "failed")
            billed = uncertain or bool(error.usage) or error.consumption_unknown
            receipt = record_provider_attempt(conn, current_job, error=error)
            details = {} if circuit_job else {**error.details, "manifest": entry}
            transition(conn, identifier, outcome, error=f"{error.code} — {error}", usage=error.usage,
                       result={**details, "request_id": error.request_id,
                               "remote_code": error.remote_code, "http_status": error.http_status,
                               "remote_param": error.remote_param, "calculated_cost_usd": receipt["calculated_cost_usd"]},
                       charge=attempt_charge(current_job, receipt, billed=billed),
                       retry_at=time.time() + max(1, error.retry_after or 2 ** job["attempt"]) if retry else 0)
    except (BackupError, DocumentError, LocalOCRError, HTTPException, OSError, ValueError, PreparationInterrupted) as error:
        text = error.detail if isinstance(error, HTTPException) else (
            str(error) if isinstance(error, (BackupError, DocumentError, LocalOCRError)) else "Traitement interrompu. Vérifiez le fichier et l’espace disque.")
        with store.transaction(write=True) as conn:
            active = one(conn, "SELECT * FROM job WHERE id=?", (identifier,))
            if active["sent"] and not sent_here:
                return
            if active["attempt"] != job["attempt"] or active["state"] not in {"running", "cancelling", "pausing"}:
                record_late_attempt(conn, active, job, provider_result)
                return
            if acknowledge_control(conn, identifier, before_send_only=True):
                return
            if active["provider"] == "openai" and active["sent"] and provider_result is None:
                error = ProviderError("outcome_unknown", "Traitement interrompu après le départ. Consommation inconnue.",
                                      consumption_unknown=True)
                record_provider_attempt(conn, active, error=error)
                transition(conn, identifier, "outcome_unknown", error=str(error), charge=active["estimate"])
                return
            receipt = record_provider_attempt(conn, active, provider_result, business="rejetée")
            details = {} if circuit_job or provider_result is None else {**provider_result, "manifest": entry}
            transition(conn, identifier, "failed", error=str(text),
                       result={**details,
                               "calculated_cost_usd": receipt["calculated_cost_usd"]} if receipt else None,
                       charge=attempt_charge(active, receipt, billed=bool(provider_result)),
                       usage=provider_result["usage"] if provider_result else None)
    finally:
        stop.set()
        keeper.join(timeout=1)


def run(store):
    store.init()
    ending = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ending.set())
    with (store.root / "worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover_publications(store)
        recover_backup_tasks(store)
        recover_pap_staging(store)
        with store.transaction(write=True) as conn:
            recover(conn, all_running=True)
        maintain_assessment_zips(store, startup=True)
        logged = 0
        cleanup_at = time.monotonic() + 60
        schedule_at = 0
        while not ending.is_set():
            if time.monotonic() >= cleanup_at:
                maintain_assessment_zips(store)
                cleanup_at = time.monotonic() + 60
            with store.transaction(write=True) as conn:
                stamp = time.time()
                if time.monotonic() >= schedule_at:
                    try:
                        schedule_backup(store, conn, stamp)
                    except ProviderError:
                        log.warning('Configuration de sauvegarde planifiée indisponible.')
                    schedule_at = time.monotonic() + 60
                if stamp - logged > 3:
                    conn.execute("""INSERT INTO settings(key,value) VALUES ('worker_heartbeat',?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(stamp),))
                    logged = stamp
                job = claim(conn)
            if job is None:
                ending.wait(0.5)
                continue
            try:
                process(store, job)
            except Exception as error:
                log.error("Job %s interrompu (%s)", job["id"], type(error).__name__)
                with store.transaction(write=True) as conn:
                    conn.execute("UPDATE job SET lease=0 WHERE id=?", (job["id"],))
                    recover(conn)
        with store.transaction(write=True) as conn:
            conn.execute("DELETE FROM settings WHERE key='worker_heartbeat'")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(Store(location()))
