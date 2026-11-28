"""Autorisation locale à usage limité pour la recette imprimée ChatGPT."""

import hashlib
from uuid import uuid4

from fastapi import HTTPException

from .copies import current
from .grading import Criterion
from .qualification_fixtures import CASES, PRINTED_DIGESTS
from .store import audit, dump, load, now

KEY = "qualification.chatgpt.plan_trial"
LIMIT = 6


def configuration(conn):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()
    return load(row["value"]) if row else None


def _binding(conn, copy_id, kind):
    source, prepared = PRINTED_DIGESTS[kind]
    body = current(conn, copy_id, history=False)
    pages, assessment, copy = body["pages"], body["assessment"], body["copy"]
    student = body["student"] or {}
    group = conn.execute("""SELECT w.id,w.name FROM school_group g JOIN workspace w ON w.id=g.workspace_id
                           WHERE g.id=?""", (assessment["group_id"],)).fetchone()
    fixture = CASES[kind]
    expected_rubric = [Criterion.model_validate(item).model_dump() for item in fixture["rubric"]]
    if (len(pages) != 1 or pages[0]["original_digest"] != source or pages[0]["digest"] != prepared
            or (student.get("student_id"), student.get("nom"), student.get("prenom"))
                != ("QA-IA", "Recette fictive", "Atelier")
            or not group or not group["name"].startswith("Recette IA fictive ")
            or assessment["title"] != f"Recette IA fictive – {kind}"
            or assessment["variant"] != "A"
            or any(assessment[key] != fixture[key] for key in ("profile", "subject", "reference"))
            or assessment["rubric"] != expected_rubric or copy.get("accommodations")
            or not copy["complete"] or copy["attendance"] != "present" or copy.get("pagination_gaps")):
        raise HTTPException(409, "La copie ou son barème diffère du cas imprimé autorisé.")
    page = pages[0]
    return {"copy_id": copy_id, "assessment_id": assessment["id"], "assessment_version": assessment["version"],
            "workspace_id": group["id"], "page_id": page["id"], "source_sha256": source, "page_digest": prepared}


def candidates(conn):
    result = {kind: [] for kind in CASES}
    for kind, (source, prepared) in PRINTED_DIGESTS.items():
        rows = conn.execute("""SELECT DISTINCT a.copy_id FROM assignment a JOIN source_page p ON p.id=a.page_id
                              JOIN source_file f ON f.id=p.file_id WHERE f.digest=? AND p.digest=? ORDER BY a.copy_id""",
                            (source, prepared))
        for row in rows:
            try:
                binding = _binding(conn, row["copy_id"], kind)
            except HTTPException:
                continue
            result[kind].append({key: binding[key] for key in ("copy_id", "assessment_id")})
    return result


def _reserved(conn, trial_id):
    return conn.execute("""SELECT count(*) FROM job WHERE json_extract(payload,'$.plan_trial')=?
                         AND sent=0 AND state IN ('queued','running','paused','cancelling','pausing')""",
                        (trial_id,)).fetchone()[0]


def status(conn, trial, account_id):
    if trial is None:
        return None
    successful = conn.execute("""SELECT 1 FROM job WHERE json_extract(payload,'$.plan_trial')=?
                                AND json_extract(result,'$.terminal_status')='completed'
                                AND json_extract(result,'$.schema_validated')=1
                                AND json_extract(result,'$.application.applied')=1 LIMIT 1""",
                              (trial["id"],)).fetchone()
    return {"model": trial["model"], "account_id": trial["account_id"],
            "copies": {kind: binding["copy_id"] for kind, binding in trial["bindings"].items()},
            "started_at": trial["started_at"], "limit": LIMIT, "used": trial["used"],
            "reserved": _reserved(conn, trial["id"]), "remaining": LIMIT - trial["used"],
            "current_account": account_id == trial["account_id"], "first_inference_succeeded": bool(successful)}


def activate(conn, account_id, model, copy_ids):
    if configuration(conn):
        raise HTTPException(409, "Le plan d’essai est déjà enregistré et son compteur est conservé.")
    if conn.execute("SELECT value FROM settings WHERE key='budget'").fetchone()[0] != "0":
        raise HTTPException(409, "L’essai sur forfait inclus exige un plafond local à zéro dollar.")
    outstanding = conn.execute("""SELECT 1 FROM job WHERE provider IS NOT NULL
        AND state IN ('queued','running','paused','cancelling','pausing') LIMIT 1""").fetchone()
    if outstanding:
        raise HTTPException(409, "Terminez ou annulez les tâches distantes ouvertes avant d’autoriser l’essai.")
    bindings = {kind: _binding(conn, copy_ids[kind], kind) for kind in CASES}
    if len({binding["workspace_id"] for binding in bindings.values()}) != 1:
        raise HTTPException(409, "Choisissez les deux copies imprimées du même espace de recette.")
    trial = {"id": uuid4().hex, "account_id": account_id, "model": model, "bindings": bindings,
             "started_at": now(), "used": 0}
    conn.execute("INSERT INTO settings(key,value) VALUES (?,?)", (KEY, dump(trial)))
    audit(conn, "plan_trial_authorized", None, {"limit": LIMIT, "plan_only_attested": True,
                                              "copies": copy_ids, "model": model})
    return status(conn, trial, account_id)


def _literal_matches(kind, regions):
    actual = "\n".join(region["text"] for region in regions)
    expected = CASES[kind]["literal"]
    if kind == "math":
        actual = "".join(actual.split()).replace("^2", "²").replace("-", "−")
        return actual == "".join(expected.split())
    return [line.rstrip() for line in actual.strip("\n").splitlines()] == expected.splitlines()


def validate_scope(conn, trial, copy_id, provider, model, account_id, kind, prepared):
    if (trial is None or provider != "chatgpt" or model != trial["model"]
            or account_id != trial["account_id"] or kind not in {"read", "grade"}):
        raise HTTPException(409, "La tâche sort du périmètre de l’essai sur forfait ChatGPT.")
    case = next((key for key, binding in trial["bindings"].items() if binding["copy_id"] == copy_id), None)
    if case is None:
        raise HTTPException(409, "Cette copie est extérieure aux deux pages imprimées autorisées.")
    binding = trial["bindings"][case]
    if _binding(conn, copy_id, case) != binding:
        raise HTTPException(409, "La source ou le barème a changé depuis l’autorisation.")
    if kind == "read":
        payload = prepared["payload"]
        if (payload != {"page_ids": [str(binding["page_id"])], "profile": CASES[case]["profile"],
                        "question_ids": ["Q1"], "language": "fr"}
                or [image["digest"] for image in prepared["images"]] != [binding["page_digest"]]):
            raise HTTPException(409, "L’entrée OCR ne correspond pas à la page imprimée autorisée.")
        return
    applied = conn.execute("""SELECT 1 FROM job WHERE kind='read' AND target=?
        AND json_extract(payload,'$.plan_trial')=? AND state='awaiting_review'
        AND json_extract(result,'$.terminal_status')='completed'
        AND json_extract(result,'$.schema_validated')=1
        AND json_extract(result,'$.application.applied')=1 LIMIT 1""", (copy_id, trial["id"])).fetchone()
    payload = prepared["payload"]
    if (not applied or prepared["images"] or payload["applicable_rules"]
            or not _literal_matches(case, payload["regions"])
            or any(region.get("crossed_out") or region.get("margin")
                   for region in payload["regions"])
            or set(prepared["criterion_ids"]) != set(CASES[case]["expected_points"])):
        raise HTTPException(409, "Relisez la réponse distante et validez le texte de la page imprimée avant la correction.")


def reserve(conn, payload, provider, estimate):
    trial = configuration(conn)
    key = payload.get("plan_trial")
    if provider == "chatgpt" and trial and not key:
        raise HTTPException(409, "Seules les deux copies de l’essai sur forfait inclus sont autorisées.")
    if not key:
        return False
    if not trial or provider != "chatgpt" or key != trial["id"] or estimate != 0:
        raise HTTPException(409, "Autorisation d’essai invalide pour cette tâche.")
    if trial["used"] + _reserved(conn, key) >= LIMIT:
        raise HTTPException(409, "Les six tentatives de l’essai sont utilisées ou déjà réservées.")
    return True


def consume(conn, job, payload, blobs):
    trial = configuration(conn)
    if not trial or payload["plan_trial"] != trial["id"] or trial["used"] >= LIMIT:
        raise HTTPException(409, "Le maximum de six tentatives est atteint.")
    if job["sent"]:
        raise HTTPException(409, "Une tentative est déjà enregistrée pour cette tâche.")
    validate_scope(conn, trial, job["target"], job["provider"], job["model"], payload["identity"],
                   job["kind"], payload["plan"])
    binding = next(item for item in trial["bindings"].values() if item["copy_id"] == job["target"])
    try:
        for key in ("source_sha256", "page_digest"):
            digest = binding[key]
            with (blobs / digest).open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                    raise HTTPException(409, "Les octets du cas imprimé ont changé.")
    except OSError:
        raise HTTPException(409, "Le fichier imprimé autorisé est indisponible.") from None
    trial["used"] += 1
    conn.execute("UPDATE settings SET value=? WHERE key=?", (dump(trial), KEY))
    audit(conn, "plan_trial_attempt_started", job["id"], {"attempt_number": trial["used"], "limit": LIMIT,
                                                          "provider": "chatgpt", "model": job["model"]})
