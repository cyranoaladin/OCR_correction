import hashlib
import time
from decimal import Decimal

from fastapi import HTTPException

from . import plan_trial
from .grading import decimal
from .store import all_rows, audit, dump, load, now, one

LEASE_SECONDS = 25
MAX_ATTEMPTS = 3
RESTORED_PROVIDER_JOBS = "restored.provider_jobs"


def micro(amount):
    return int(decimal(amount) * 1_000_000)


def dollars(micros):
    return format(Decimal(micros) / 1_000_000, "f")


def budget_version(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='budget.version'").fetchone()
    return int(row["value"]) if row else 1


def budget(conn):
    limit = int(one(conn, "SELECT value FROM settings WHERE key='budget'")["value"])
    totals = one(conn, """SELECT
        coalesce(sum(CASE WHEN state IN ('queued','running','paused','cancelling','pausing') THEN estimate ELSE 0 END),0) AS reserved,
        coalesce(sum(charged),0) AS used,
        coalesce(sum(CASE WHEN charged>0 AND json_extract(result,'$.calculated_cost_usd') IS NULL
                          THEN charged ELSE 0 END),0) AS unknown,
        count(CASE WHEN state='outcome_unknown' AND json_extract(result,'$.late_response') IS NULL THEN 1 END)
            AS unknown_attempts
        FROM job""")
    erased = conn.execute("SELECT value FROM settings WHERE key='privacy.aggregate_micros'").fetchone()
    if erased:
        totals["used"] += int(erased["value"])
        totals["unknown"] += int(erased["value"])
    totals["limit"] = limit
    totals["remaining"] = max(0, limit - totals["reserved"] - totals["used"])
    unknown_attempts = totals.pop("unknown_attempts")
    return {**{key: dollars(value) for key, value in totals.items()}, "version": budget_version(conn),
            "unknown_attempts": unknown_attempts}


def set_budget(conn, value, *, expected_version=None, api_explicit=False):
    version = budget_version(conn)
    if expected_version is not None and expected_version != version:
        raise HTTPException(409, {"message": "Le plafond local a changé. Relisez le montant actuel avant d’enregistrer.",
                                  "current_version": version})
    amount = micro(value)
    if amount and not api_explicit and plan_trial.configuration(conn):
        raise HTTPException(409, "Le plafond reste à zéro dollar pour cet essai limité au forfait inclus.")
    current = one(conn, "SELECT value FROM settings WHERE key='budget'")["value"]
    if amount != int(current):
        figures = budget(conn)
        if api_explicit and amount < micro(figures["used"]) + micro(figures["reserved"]):
            raise HTTPException(409, "Le plafond doit couvrir les montants imputés et les réservations en cours.")
        conn.execute("UPDATE settings SET value=? WHERE key='budget'", (str(amount),))
        conn.execute("""INSERT INTO settings(key,value) VALUES ('budget.version',?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(version + 1),))
    return budget(conn)


def job_public(row):
    result = load(row["result"]) if row["result"] else None
    if isinstance(result, dict):
        result = {key: value for key, value in result.items() if key not in {"raw_output", "manifest"}}
        if row["kind"] == "identity_detect":
            result = {"added_masks": result["added_masks"]}
        elif row["kind"] in {"assessment_zip", "copy_pdf"}:
            result.pop("stamp", None)
    if isinstance(result, dict):
        calculated = result.get("calculated_cost_usd")
    else:
        calculated = None
    entry = load(row["payload"]) if row["provider"] else {}
    return {**{key: row[key] for key in ("id", "kind", "target", "provider", "model", "state", "attempt", "priority",
                                         "error", "created_at", "updated_at", "retry_at")},
            "estimate": dollars(row["estimate"]), "charged": None, "estimated_consumption": dollars(row["charged"]),
            "pricing": entry.get("pricing"), "calculated_cost_usd": calculated,
            "consumption_unknown": bool(row["charged"] and calculated is None),
            "single_send": bool(entry.get("single_send")),
            "usage": load(row["usage"]) if row["usage"] else None, "result": result}


def fingerprint(kind, target, payload, provider, model):
    return hashlib.sha256(dump([kind, target, provider, model, payload]).encode()).hexdigest()


def enqueue(conn, kind, target, payload, provider=None, model=None, estimate="0", parent=None):
    digest = fingerprint(kind, target, payload, provider, model)
    if parent is None:
        cached = conn.execute("""SELECT * FROM job WHERE fingerprint=?
                               AND state IN ('queued','running','paused','succeeded','awaiting_review','outcome_unknown')
                               ORDER BY id DESC LIMIT 1""", (digest,)).fetchone()
        if cached:
            return job_public(dict(cached))
    else:
        payload = {**payload, "parent": parent}
    amount = micro(estimate)
    pricing = payload.get("pricing") if provider == "openai" else None
    if pricing and pricing.get("cost_usd") is not None and micro(pricing["cost_usd"]) > amount:
        raise HTTPException(409, "Le montant prévu doit couvrir le coût estimé de l’opération.")
    limited = plan_trial.reserve(conn, payload, provider, amount) if provider else False
    if provider and not limited and (amount <= 0 or amount > micro(budget(conn)["remaining"])):
        raise HTTPException(409, "Budget local insuffisant. Vérifiez le plafond et les réservations.")
    stamp = now()
    row = one(conn, """INSERT INTO job(kind,target,fingerprint,provider,model,payload,estimate,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?) RETURNING *""", (kind, target, digest, provider, model, dump(payload), amount, stamp, stamp))
    conn.execute("INSERT INTO job_event(job_id,state,date) VALUES (?,?,?)", (row["id"], "queued", stamp))
    return job_public(row)


def transition(conn, job_id, state, *, error=None, result=None, usage=None, charge=0, retry_at=0):
    if state in {"succeeded", "failed", "cancelled"} and conn.execute(
        "SELECT 1 FROM job WHERE id=? AND kind IN ('pap_import','pap_ocr')", (job_id,)
    ).fetchone():
        conn.execute("PRAGMA secure_delete=ON")
    stamp = now()
    conn.execute("""UPDATE job SET state=?,lease=NULL,retry_at=?,updated_at=?,error=?,result=?,usage=?,
        charged=charged+?,sent=0 WHERE id=?""",
                 (state, retry_at, stamp, error, dump(result) if result is not None else None,
                  dump(usage) if usage is not None else None, charge, job_id))
    conn.execute("INSERT INTO job_event(job_id,state,date) VALUES (?,?,?)", (job_id, state, stamp))


def public_task_row(conn, identifier):
    return one(conn, """SELECT * FROM job WHERE id=? AND kind NOT IN
               ('pap_import','pap_ocr','circuit_verify_blind','circuit_verify_qualification')""", (identifier,))


def restored_provider_jobs(conn):
    record = conn.execute("SELECT value FROM settings WHERE key=?", (RESTORED_PROVIDER_JOBS,)).fetchone()
    return load(record[0]) if record else {}


def held_for_preflight(row, held):
    return row["provider"] is not None and held.get(str(row["id"])) == row["fingerprint"]


def recover(conn, *, all_running=False):
    query = "SELECT * FROM job WHERE state IN ('running','cancelling','pausing')"
    rows = all_rows(conn, query if all_running else query + " AND lease<?", () if all_running else (time.time(),))
    for row in rows:
        if row["provider"] and row["sent"]:
            transition(conn, row["id"], "outcome_unknown", charge=row["estimate"],
                       error="Requête interrompue après préparation de l’envoi. Consommation distante inconnue.")
            if row["provider"] == "openai":
                pricing = load(row["payload"]).get("pricing") or {}
                audit(conn, "provider_attempt", row["id"], {
                    "date": now(), "attempt": row["attempt"], "provider": "openai", "model": row["model"],
                    "status": "outcome_unknown", "sent": True, "request_id": None, "response_id": None,
                    "http_status": None, "schema_validation": "non aboutie", "business_validation": "non appliquée",
                    "consumption": None, "consumption_unknown": True,
                    "cost_estimate": pricing.get("cost_usd"), "pricing_version": pricing.get("pricing_version"),
                    "local_reserved_estimate": dollars(row["estimate"]), "calculated_cost_usd": None,
                    "billed_cost": None, "account_balance": None,
                })
        elif row["state"] == "cancelling":
            transition(conn, row["id"], "cancelled")
        elif row["state"] == "pausing":
            progress = load(row["result"]) if row["kind"] in {"import", "assessment_zip", "copy_pdf"} and row["result"] else None
            transition(conn, row["id"], "paused", result=progress)
        elif row["attempt"] >= MAX_ATTEMPTS:
            transition(conn, row["id"], "failed", error="Traitement interrompu trop de fois. Vérifiez le service avant de relancer.")
        else:
            transition(conn, row["id"], "queued")


def can_send(conn, row):
    if held_for_preflight(row, restored_provider_jobs(conn)):
        return False
    if row["provider"] == "chatgpt" and row["estimate"] == 0 and load(row["payload"]).get("plan_trial"):
        return True
    figures = budget(conn)
    return micro(figures["used"]) + micro(figures["reserved"]) <= micro(figures["limit"])


def claim(conn):
    while True:
        row = conn.execute("""SELECT * FROM job AS pending WHERE state='queued' AND retry_at<=?
            AND (provider IS NULL OR NOT EXISTS (SELECT 1 FROM json_each(coalesce(
                (SELECT value FROM settings WHERE key=?), '{}')) AS held
                WHERE held.key=CAST(pending.id AS TEXT) AND held.value=pending.fingerprint))
            AND NOT EXISTS (SELECT 1 FROM job AS dependency
                WHERE dependency.id=json_extract(pending.payload,'$.qualification_read_job')
                AND dependency.state IN ('queued','running','paused','pausing','cancelling'))
            ORDER BY priority DESC,id LIMIT 1""", (time.time(), RESTORED_PROVIDER_JOBS)).fetchone()
        if row is None:
            return None
        if not row["provider"] or can_send(conn, row):
            break
        transition(conn, row["id"], "paused", error="Plafond local insuffisant. Relevez le plafond avant de reprendre.")
    stamp = now()
    active = one(conn, """UPDATE job SET state='running',attempt=attempt+1,lease=?,updated_at=?
                         WHERE id=? RETURNING *""", (time.time() + LEASE_SECONDS, stamp, row["id"]))
    conn.execute("INSERT INTO job_event(job_id,state,date) VALUES (?,?,?)", (row["id"], "running", stamp))
    return active


def control(conn, identifier, action, priority=None):
    row = one(conn, "SELECT * FROM job WHERE id=?", (identifier,))
    old = row["state"]
    if action in {"resume", "retry"} and held_for_preflight(row, restored_provider_jobs(conn)):
        raise HTTPException(409, "Cet envoi provient d’une archive. Annulez-le avant de préparer un nouvel aperçu.")
    if action == "pause" and old in {"queued", "running"}:
        if old == "running":
            if row["provider"] and row["sent"]:
                raise HTTPException(409, "L’envoi au fournisseur a déjà commencé. Vous pouvez encore annuler son application locale.")
            conn.execute("UPDATE job SET state='pausing' WHERE id=?", (identifier,))
        else:
            transition(conn, identifier, "paused")
    elif action == "resume" and old == "paused":
        transition(conn, identifier, "queued")
    elif action == "cancel" and old in {"queued", "running", "paused", "pausing"}:
        if old in {"running", "pausing"}:
            conn.execute("UPDATE job SET state='cancelling' WHERE id=?", (identifier,))
        else:
            transition(conn, identifier, "cancelled")
    elif action == "retry" and old in {"outcome_unknown", "failed", "cancelled"}:
        if row["kind"] in {"backup_create", "backup_restore"}:
            transition(conn, identifier, "queued")
            return job_public(one(conn, "SELECT * FROM job WHERE id=?", (identifier,)))
        payload = load(row["payload"])
        if payload.get("single_send") or (row["provider"] == "openai" and old == "outcome_unknown"):
            raise HTTPException(409, "Préparez un nouvel aperçu avant tout nouvel envoi.")
        return enqueue(conn, row["kind"], row["target"], payload, row["provider"],
                       row["model"], dollars(row["estimate"]), parent=row["id"])
    elif action != "priority":
        raise HTTPException(409, "Cette action est indisponible dans l’état actuel de la tâche.")
    if priority is not None:
        conn.execute("UPDATE job SET priority=? WHERE id=?", (priority, identifier))
    return job_public(one(conn, "SELECT * FROM job WHERE id=?", (identifier,)))
