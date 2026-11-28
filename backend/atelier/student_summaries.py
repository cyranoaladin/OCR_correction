"""Versioned drafts based on admissible longitudinal observations."""

import hmac
import re
from decimal import Decimal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .api_pricing import api_quote
from .feedback import draft_warnings
from .idempotency import Mutation, replay_job
from .jobs import budget, dollars, enqueue, micro
from .operations import api_preflight_token, connected_identity, issued_api_preflight, preview_account, provider_exception
from .provider_payload import contract_fingerprint
from .providers import ProviderError, account_stamp, provider_identity, provider_status, record_qualification
from .reports import anonymous_metadata, student_report
from .store import audit, dump, load, one

KIND = "student_summary"
QUALIFICATION = f"qualify_{KIND}"
ACTIVE = ("queued", "running", "paused", "pausing", "cancelling")
OVERCLAIM = re.compile(r"\b(?:progression|régression) (?:démontrée|certaine|confirmée)|"
                       r"\b(?:a |as |avez )(?:nettement )?(?:progressé|régressé)\b", re.IGNORECASE)


def local_session(request: Request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez la synthèse depuis l’Atelier local.")


router = APIRouter(dependencies=[Depends(local_session)])


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=r"^[A-Za-z0-9_.:/-]{1,160}$")
    estimate: str = Field(pattern=r"^(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,6})?$")
    assessment_ids: list[int] = Field(default_factory=list, max_length=150)


class Dispatch(Selection):
    preview_token: str = Field(pattern=r"^[0-9a-f]{96}$")
    account_stamp: str = Field(pattern=r"^[0-9a-f]{64}$")


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: int = Field(ge=1)
    version: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=6000)


def witness():
    common = {"profile": "Première EDS mathématiques", "variant": "V1", "question": "Q1",
              "criterion": "Justifier la démarche", "skill": "Justifier", "difficulty": "standard",
              "proof_kind": "write", "adapted": False}
    return {"language": "fr", "observations": [
        {**common, "observation_id": "O1", "assessment": "E1", "date": "2026-11-10",
         "result": "complete", "error_kind": None},
        {**common, "observation_id": "O2", "assessment": "E2", "date": "2026-11-20",
         "result": "partial", "error_kind": "justification"},
    ]}


def projection(conn, identifier, selection):
    report = student_report(conn, identifier)
    wanted = set(selection)
    evaluations = {item["assessment_id"]: item for item in report["evaluations"]}
    if len(wanted) != len(selection) or wanted - evaluations.keys():
        raise HTTPException(422, "La sélection contient une évaluation inconnue ou en double.")
    scope = [item for key, item in evaluations.items() if not wanted or key in wanted]
    included = {item["assessment_id"] for item in scope}
    observations, sources, aliases = [], [], {}
    variants, questions = {}, {}
    clean = anonymous_metadata(conn, report["student"]["workspace_id"])
    for item in report["observations"]:
        assessment_id = item["assessment_id"]
        if assessment_id not in included or not item["proof"]:
            continue
        if not item["proof"].get("text") and not item["proof"].get("page_id"):
            continue
        # Labels may contain names. The full proof and the decision text stay on this machine.
        alias = aliases.setdefault(assessment_id, f"E{len(aliases) + 1}")
        variant = variants.setdefault(item["variant"], f"V{len(variants) + 1}")
        assessment_questions = questions.setdefault(assessment_id, {})
        question = assessment_questions.setdefault(item["question"], f"Q{len(assessment_questions) + 1}")
        reference = f"O{len(sources) + 1}"
        observations.append({
            "observation_id": reference, "assessment": alias, "date": item["date"], "profile": item["profile"],
            "variant": variant, "question": question,
            "criterion": clean(item["label"]), "skill": clean(item.get("skill") or ""), "difficulty": item["difficulty"],
            "error_kind": item["error_kind"], "result": "complete" if Decimal(item["points"]) == Decimal(item["max"]) else "partial",
            "proof_kind": item["proof"].get("kind", "write"), "adapted": bool(evaluations[assessment_id].get("adaptation")),
        })
        sources.append({key: item[key] for key in ("copy_id", "snapshot_id", "criterion_id", "assessment_id")}
                       | {"observation_id": reference, "question": item["question"]})
    selected = [{key: item[key] for key in ("assessment_id", "title", "date", "variant", "evaluation_version",
                                           "condition_version", "attendance", "has_newer_attempt")}
                | {"included": item["assessment_id"] in aliases} for item in scope]
    return {"payload": {"language": "fr", "observations": observations}, "sources": sources, "scope": selected}


def summary_plan(conn, identifier, selection):
    if identifier is None:
        if selection:
            raise HTTPException(422, "La qualification utilise uniquement ses observations fictives.")
        context = {"payload": witness(), "sources": [], "scope": []}
    else:
        context = projection(conn, identifier, selection)
        assessments = {item["assessment_id"] for item in context["sources"]}
        if len(assessments) < 2:
            raise HTTPException(409, "Choisissez au moins deux évaluations avec des observations validées et une preuve.")
        if len(context["sources"]) > 150:
            raise HTTPException(422, "Choisissez un périmètre plus court, avec au plus 150 observations.")
    return {**context, "assessment_ids": sorted(selection), "images": [], "contract_stamp": contract_fingerprint(KIND)}


def is_current(store, conn, job, entry, *, check_connection=True):
    if check_connection:
        try:
            if entry["identity"] != provider_identity(store.config, "openai"):
                return False
        except ProviderError:
            return False
    try:
        return entry["plan"] == summary_plan(conn, job["target"], entry["plan"]["assessment_ids"])
    except HTTPException:
        return False


def validate_result(plan, result, *, witness_only=False):
    observations = {item["observation_id"]: item["result"] for item in plan["payload"]["observations"]}
    used = set()
    for part in result["sections"]:
        text = part["text"].strip()
        warnings = draft_warnings(text)
        if not text or warnings or OVERCLAIM.search(text):
            raise HTTPException(422, warnings[0] if warnings else "La formulation du brouillon dépasse les observations.")
        for evidence in part["evidence"]:
            key = evidence["observation_id"]
            if observations.get(key) != evidence["result"]:
                raise HTTPException(422, "Une citation ne correspond pas à une observation admissible.")
            used.add(key)
    if witness_only and used != observations.keys():
        raise HTTPException(422, "Le témoin exige les deux observations avec leurs résultats exacts.")


def apply_result(store, conn, job, entry, result):
    if not is_current(store, conn, job, entry):
        return {"applied": False}
    qualified = job["kind"] == QUALIFICATION
    validate_result(entry["plan"], result["result"], witness_only=qualified)
    if qualified:
        try:
            record_qualification(store.config, "openai", job["model"], KIND, result, entry["identity"])
        except ProviderError as error:
            raise HTTPException(409, str(error)) from None
        result["pedagogical_validated"] = True
        return None
    return {"applied": True, "draft_only": True}


def prepared(store, conn, identifier, payload):
    identity = connected_identity(store, "openai")
    account = preview_account(store, "openai")
    if account["stamp"] != account_stamp(identity):
        raise HTTPException(409, "La connexion a changé. Préparez un nouvel aperçu.")
    qualified = KIND in provider_status(store.config)["openai"]["qualified"].get(payload.model, {})
    kind = KIND if identifier is not None else QUALIFICATION
    if identifier is None and qualified:
        raise HTTPException(409, "Ce modèle est déjà qualifié pour la synthèse d’élève sur ce projet.")
    if identifier is not None and not qualified:
        raise HTTPException(409, "Qualifiez d’abord la synthèse d’élève pour ce modèle dans Paramètres.")
    if conn.execute("SELECT 1 FROM job WHERE kind=? AND target IS ? AND state IN (SELECT value FROM json_each(?))",
                    (kind, identifier, dump(ACTIVE))).fetchone():
        raise HTTPException(409, "Un traitement de synthèse est déjà en cours pour ce périmètre.")
    plan = summary_plan(conn, identifier, payload.assessment_ids)
    pricing = api_quote(payload.model, KIND, plan["payload"])
    entry = {"plan": plan, "identity": identity, "single_send": True, "pricing": pricing}
    return kind, entry, account


def seal(store, identifier, payload, entry, figures, nonce):
    return nonce + api_preflight_token(store, [KIND, identifier, payload.model, payload.estimate, entry], figures, nonce)


def preview(request, payload, identifier=None):
    store = request.app.state.store
    with store.transaction(write=True) as conn:
        _, entry, account = prepared(store, conn, identifier, payload)
        figures = budget(conn)
        token = seal(store, identifier, payload, entry, figures, uuid4().hex)
        issued_api_preflight(conn, token, issue=True)
        reserve = micro(payload.estimate)
        blocker = None
        cost = entry["pricing"]["cost_usd"]
        if reserve <= 0 or reserve > micro(figures["remaining"]):
            blocker = "Indiquez un montant supérieur à zéro et dans le budget local disponible."
        elif cost is not None and micro(cost) > reserve:
            blocker = "Le montant prévu doit couvrir le coût estimé de l’opération."
        return {"preview_token": token, "account_stamp": account["stamp"], "account": account["label"],
                "model": payload.model, "scope": entry["plan"]["scope"], "pricing": entry["pricing"],
                "observations": len(entry["plan"]["payload"]["observations"]), "reserve": dollars(reserve),
                "budget": figures, "maximum_sends": 1, "send_blocker": blocker}


def dispatch(request, payload, identifier=None):
    store = request.app.state.store
    mutation = Mutation.for_request(payload.preview_token, [KIND, identifier], payload.model_dump(), "job")
    with store.transaction(write=True) as conn:
        repeated = replay_job(conn, mutation)
        if repeated:
            return repeated
        kind, entry, account = prepared(store, conn, identifier, payload)
        token = seal(store, identifier, payload, entry, budget(conn), payload.preview_token[:32])
        if payload.account_stamp != account["stamp"] or not hmac.compare_digest(token, payload.preview_token):
            raise HTTPException(409, "Le périmètre ou le budget a changé. Préparez un nouvel aperçu.")
        issued_api_preflight(conn, payload.preview_token)
        job = enqueue(conn, kind, identifier, {**entry, "preview_nonce": token[:32]}, "openai", payload.model, payload.estimate)
        mutation.record(conn, job["id"])
        return job


@router.post("/providers/openai/student-summary/preview")
def preview_qualification(request: Request, payload: Selection):
    return preview(request, payload)


@router.post("/providers/openai/student-summary", status_code=202)
def launch_qualification(request: Request, payload: Dispatch):
    return dispatch(request, payload)


@router.get("/providers/openai/student-summary")
def qualification_status(request: Request):
    store = request.app.state.store
    try:
        identity = provider_identity(store.config, "openai")
    except ProviderError as error:
        raise provider_exception(error) from None
    with store.transaction() as conn:
        task = conn.execute("""SELECT id,state,model,error FROM job WHERE kind=?
                              AND json_extract(payload,'$.identity')=? ORDER BY id DESC LIMIT 1""",
                            (QUALIFICATION, identity)).fetchone()
        return {"task": dict(task) if task else None}


@router.post("/students/{identifier}/summary/preview")
def preview_student_summary(request: Request, identifier: int, payload: Selection):
    return preview(request, payload, identifier)


@router.post("/students/{identifier}/summary", status_code=202)
def launch_student_summary(request: Request, identifier: int, payload: Dispatch):
    return dispatch(request, payload, identifier)


def accepted_summary(conn, identifier):
    row = conn.execute("""SELECT id,target,payload,result FROM job WHERE kind=? AND target=?
                          AND json_type(result,'$.review')='object'
                          ORDER BY json_extract(result,'$.review.version') DESC LIMIT 1""", (KIND, identifier)).fetchone()
    if row is None:
        return None, None
    return dict(row), load(row["result"])["review"]


def latest_draft(conn, identifier):
    row = conn.execute("""SELECT id,target,model,payload,result FROM job WHERE kind=? AND target=?
                          AND state='awaiting_review' AND json_extract(result,'$.application.draft_only')=1
                          ORDER BY id DESC LIMIT 1""", (KIND, identifier)).fetchone()
    return dict(row) if row else None


def summary_status(store, conn, identifier):
    accepted_job, accepted = accepted_summary(conn, identifier)
    if accepted:
        accepted["state"] = ("current" if is_current(store, conn, accepted_job, load(accepted_job["payload"]),
                                                      check_connection=False) else "stale")
    latest = latest_draft(conn, identifier)
    draft = None
    if latest:
        entry = load(latest["payload"])
        result = load(latest["result"])
        state = "accepted" if result.get("review") else "pending"
        if not is_current(store, conn, latest, entry, check_connection=False):
            state = "stale"
        draft = {"job_id": latest["id"], "model": result.get("model") or latest["model"], "state": state,
                 "sections": result["result"]["sections"], "sources": entry["plan"]["sources"]}
    task = conn.execute("SELECT id,state,error FROM job WHERE kind=? AND target=? ORDER BY id DESC LIMIT 1",
                        (KIND, identifier)).fetchone()
    return {"accepted": accepted, "draft": draft, "task": dict(task) if task else None}


@router.get("/students/{identifier}/summary")
def read_summary(request: Request, identifier: int):
    store = request.app.state.store
    with store.transaction() as conn:
        one(conn, "SELECT id FROM student WHERE id=?", (identifier,))
        return summary_status(store, conn, identifier)


@router.put("/students/{identifier}/summary")
def review_summary(request: Request, identifier: int, payload: Review):
    store = request.app.state.store
    text = payload.text.strip()
    warnings = draft_warnings(text)
    if not text or warnings or OVERCLAIM.search(text):
        raise HTTPException(422, warnings[0] if warnings else "Formulez un constat fondé sur les preuves affichées.")
    with store.transaction(write=True) as conn:
        _, accepted = accepted_summary(conn, identifier)
        draft = latest_draft(conn, identifier)
        if (payload.version != (accepted["version"] if accepted else 0) or not draft or draft["id"] != payload.job_id
                or not is_current(store, conn, draft, load(draft["payload"]), check_connection=False)):
            raise HTTPException(409, "Le texte ou ses observations ont changé. Actualisez la synthèse avant de la valider.")
        result = load(draft["result"])
        if result.get("review"):
            raise HTTPException(409, "Ce brouillon a déjà été relu. Préparez un nouveau brouillon pour le remplacer.")
        references = {item["observation_id"] for section in result["result"]["sections"] for item in section["evidence"]}
        sources = [item for item in load(draft["payload"])["plan"]["sources"] if item["observation_id"] in references]
        review = {"job_id": draft["id"], "text": text, "version": payload.version + 1,
                  "model": result.get("model") or draft["model"], "author": request.app.state.review_actor,
                  "sources": sources}
        conn.execute("UPDATE job SET result=? WHERE id=?", (dump({**result, "review": review}), draft["id"]))
        audit(conn, "student_summary_review", draft["id"], {"version": review["version"], "author": review["author"]})
        return {"accepted": {**review, "state": "current"}}
