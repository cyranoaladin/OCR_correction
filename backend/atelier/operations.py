import hashlib
import hmac
import shutil
import time
from secrets import token_hex
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from . import plan_trial, provider_siwc
from .api_pricing import api_quote
from .assistance import VerificationReason, plan, preflight_request_fingerprint, verification_metadata, verification_options, verification_scope
from .circuit_preparation import LEGACY_ASSISTANCE, assert_ancienne_copie, assert_circuit_non_actif
from .copies import conditions_for, current, get_assessment, get_copy, page_record
from .documents import DocumentError, crop_size, limits
from .grading import IDENTIFIER
from .idempotency import Mutation, MutationKey, record_batch, replay_batch, replay_job
from .local_ocr import available as local_ocr_available
from .jobs import budget, control, dollars, enqueue, job_public, micro, public_task_row, set_budget
from .provider_storage import load_record, record_lock, save_record
from .provider_payload import structured_grade
from .providers import (ProviderError, account_stamp, configure_provider, provider_account_preview, provider_identity,
                        provider_models, provider_status, start_chatgpt_signin)
from .sandbox import isolation_available
from .release import VERSION
from .store import all_rows, dump, load, one, require_version

router = APIRouter()


class ProviderSelection(BaseModel):
    provider: Literal["openai", "chatgpt"]
    model: str = Field(min_length=1, max_length=180)
    estimate: str
    account_stamp: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Qualification(ProviderSelection):
    capability: Literal["read", "grade", "verify"] | None = None


class JobInput(ProviderSelection):
    version: int
    kind: Literal["read", "grade", "verify", "feedback"]
    question: str | None = Field(default=None, max_length=180)
    page_id: int | None = None
    plan_trial: StrictBool = False
    criterion_id: str | None = Field(default=None, pattern=IDENTIFIER)
    verification_reason: VerificationReason | None = None
    preview_token: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{64}|[0-9a-f]{96})$")


class LocalVerification(BaseModel):
    version: int
    question: str = Field(min_length=1, max_length=180)
    criterion_id: str | None = Field(default=None, pattern=IDENTIFIER)
    verification_reason: VerificationReason


class TrialCopies(BaseModel):
    math: int = Field(ge=1)
    python: int = Field(ge=1)


class PlanTrialInput(BaseModel):
    model: str = Field(pattern=r"^[A-Za-z0-9_.:/-]{1,160}$")
    account_id: str = Field(min_length=1, max_length=128)
    copies: TrialCopies
    plan_only_confirmed: StrictBool


class BatchEntry(BaseModel):
    copy_id: int
    version: int


class BatchJob(ProviderSelection):
    kind: Literal["read", "grade", "verify", "feedback"]
    question: str | None = Field(default=None, max_length=180)
    entries: list[BatchEntry] = Field(min_length=1, max_length=100)
    criterion_id: str | None = Field(default=None, pattern=IDENTIFIER)
    verification_reason: VerificationReason | None = None
    preview_token: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    preview_nonce: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class LocalRead(BaseModel):
    version: int
    page_id: int


class BudgetInput(BaseModel):
    limit: str
    version: int = Field(ge=1, description="Version du plafond renvoyée par GET /api/v1/providers.")
    provider: Literal["openai"] | None = None


DefaultModelProfile = Literal["read", "grade", "verify"]


class DefaultModel(BaseModel):
    version: int = Field(ge=1)
    model: str | None = Field(pattern=r"^[A-Za-z0-9_.:/-]{1,160}$")
    capability: DefaultModelProfile | None = None


class ProviderChange(BaseModel):
    provider: Literal["openai", "api", "chatgpt", "siwc"] = "openai"
    action: Literal["configure", "select", "disconnect"] = "configure"
    revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$",
                                 description="Révision renvoyée par GET /providers pour le connecteur choisi.")
    api_key: str | None = None
    project: str | None = None
    organization: str | None = None
    account_id: str | None = None


class Control(BaseModel):
    action: Literal["pause", "resume", "cancel", "retry", "priority"]
    priority: int | None = Field(default=None, ge=-100, le=100)


def provider_exception(error):
    if error.code == "conflict":
        return HTTPException(409, {"code": error.code, "message": str(error),
                                   "current_revision": error.details["current_revision"]})
    if error.code in {"auth", "invalid_input"}:
        status = 422
    elif error.code == "rate_limit":
        status = 429
    else:
        status = 503
    return HTTPException(status, {"code": error.code, "message": str(error)})


def default_model_key(provider, capability=None):
    key = f"provider.default_model.{provider}"
    return f"{key}.{capability}" if capability else key


def default_model(conn, provider, capability=None):
    key = default_model_key(provider, capability)
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    # Old installations retain their existing model until a profile is set explicitly.
    if row is None and capability:
        return default_model(conn, provider)
    return load(row["value"]) if row else {"model": None, "version": 1}


@router.get("/providers")
def providers(request: Request):
    store = request.app.state.store
    status = provider_status(store.config)
    with store.transaction() as conn:
        current_budget = budget(conn)
        status["chatgpt"]["plan_trial"] = plan_trial.status(
            conn, plan_trial.configuration(conn),
            status["chatgpt"]["active_account"] if status["chatgpt"]["configured"] else None
        )
        status["chatgpt"]["plan_trial_candidates"] = plan_trial.candidates(conn)
        for provider in ("openai", "chatgpt"):
            status[provider]["default_model"] = default_model(conn, provider)
            status[provider]["default_models"] = {capability: default_model(conn, provider, capability)
                                                  for capability in ("read", "grade", "verify")}
    return {**status, "budget": {**current_budget, "uncertain": current_budget["unknown"]}}


@router.put("/providers")
def provider_update(request: Request, payload: ProviderChange):
    try:
        return configure_provider(request.app.state.store.config, payload.model_dump(exclude_unset=True))
    except ProviderError as error:
        raise provider_exception(error) from None


@router.post("/providers/chatgpt/signin")
def signin(request: Request, payload: dict):
    try:
        return start_chatgpt_signin(request.app.state.store.config, payload.get("account_id"))
    except ProviderError as error:
        raise provider_exception(error) from None


@router.get("/providers/chatgpt/signin/reprise")
def resume_signin(request: Request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"same-site", "cross-site"}:
        raise HTTPException(403, "Ouvrez les paramètres de connexion depuis l’Atelier local.")
    url = provider_siwc.resume_browser_signin(request.app.state.store.config)
    return JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})


@router.get("/providers/{provider}/models")
def models(request: Request, provider: Literal["openai", "chatgpt"]):
    try:
        return {"models": provider_models(request.app.state.store.config, provider)}
    except ProviderError as error:
        raise provider_exception(error) from None


@router.put("/providers/{provider}/default-model")
def set_default_model(request: Request, provider: Literal["openai", "chatgpt"], payload: DefaultModel):
    with request.app.state.store.transaction(write=True) as conn:
        current = default_model(conn, provider, payload.capability)
        require_version(current, payload.version)
        if payload.model == current["model"]:
            return current
        updated = {"model": payload.model, "version": payload.version + 1}
        conn.execute("""INSERT INTO settings(key,value) VALUES (?,?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                     (default_model_key(provider, payload.capability), dump(updated)))
        return updated


def connected_identity(store, provider):
    try:
        identity = provider_identity(store.config, provider)
    except ProviderError as error:
        raise provider_exception(error) from None
    if not identity:
        raise HTTPException(409, "Configurez et sélectionnez ce compte avant de continuer.")
    return identity


@router.post("/providers/chatgpt/plan-trial")
def authorize_plan_trial(request: Request, payload: PlanTrialInput):
    if not payload.plan_only_confirmed:
        raise HTTPException(422, "Confirmez le réglage ChatGPT qui empêche l’utilisation de crédits additionnels.")
    store = request.app.state.store
    identity = connected_identity(store, "chatgpt")
    if identity != payload.account_id:
        raise HTTPException(409, "Sélectionnez le compte ChatGPT concerné avant de confirmer le forfait.")
    with store.transaction() as conn:
        if plan_trial.configuration(conn):
            raise HTTPException(409, "Le plan d’essai est déjà enregistré et son compteur est conservé.")
    try:
        supported = provider_models(store.config, "chatgpt")
    except ProviderError as error:
        raise provider_exception(error) from None
    if payload.model not in supported:
        raise HTTPException(409, "Choisissez un modèle disponible dans le catalogue de ce compte.")
    with store.transaction(write=True) as conn:
        if connected_identity(store, "chatgpt") != identity:
            raise HTTPException(409, "Le compte sélectionné a changé.")
        return plan_trial.activate(conn, identity, payload.model, payload.copies.model_dump())


@router.post("/providers/qualify", status_code=202)
def qualify_provider(request: Request, payload: Qualification, key: MutationKey = None):
    store = request.app.state.store
    mutation = Mutation.for_request(key, "provider-qualification", payload.model_dump(), "job_batch")
    with store.transaction() as conn:
        previous = replay_batch(conn, mutation)
        if previous is not None:
            return previous
        if payload.provider == "openai":
            raise HTTPException(409, "Préparez l’essai borné dans Qualification OpenAI Responses API.")
        if plan_trial.configuration(conn):
            raise HTTPException(409, "L’essai utilise directement la lecture des deux copies imprimées autorisées.")
    identity = connected_identity(store, payload.provider)
    kinds = [payload.capability] if payload.capability else ["read", "grade"]
    from .grading import decimal
    estimate = payload.estimate
    if len(kinds) == 2:
        total = decimal(estimate)
        estimate = format((total / 2).quantize(decimal("0.000001")), "f")
        if decimal(estimate) * 2 > total:
            raise HTTPException(422, "Utilisez un montant divisible par deux à six décimales.")
    with store.transaction(write=True) as conn:
        previous = replay_batch(conn, mutation)
        if previous is not None:
            return previous
        if plan_trial.configuration(conn):
            raise HTTPException(409, "L’essai utilise directement la lecture des deux copies imprimées autorisées.")
        jobs = [enqueue(conn, f"qualify_{kind}", None, {"identity": identity, "fixture": "v1", "kind": kind},
                        payload.provider, payload.model, estimate) for kind in kinds]
        record_batch(conn, mutation, jobs)
        return {"jobs": jobs}


def preview_account(store, provider):
    try:
        return provider_account_preview(store.config, provider)
    except ProviderError as error:
        raise provider_exception(error) from None


def verify_account(store, payload):
    identity = connected_identity(store, payload.provider)
    if payload.account_stamp is not None and payload.account_stamp != account_stamp(identity):
        raise HTTPException(409, "Le compte sélectionné a changé depuis l’aperçu. Préparez un nouvel aperçu.")
    return identity


def data_categories(kind, visual_evidence=False):
    if kind == "read":
        return ["Images JPEG masquées", "Identifiants de page, profil, langue et questions"]
    if kind == "feedback":
        return ["Décisions de correction retenues", "Preuves relues et pseudonymisées"]
    categories = ["Transcriptions validées et repères de régions", "Sujet, consignes et références pertinentes",
                  "Barème et éventuelles règles d’aménagement applicables"]
    if visual_evidence:
        categories.append("Extraits JPEG masqués des figures, tableaux ou graphiques relus")
    return categories


@router.get("/copies/{identifier}/verification/options")
def options_for_verification(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        assert_ancienne_copie(conn, identifier)
        return verification_options(current(conn, identifier, history=False))


@router.post("/copies/{identifier}/verification/preview")
def prepare_verification(request: Request, identifier: int, payload: LocalVerification):
    store = request.app.state.store
    with store.transaction() as conn:
        assert_ancienne_copie(conn, identifier)
        body = current(conn, identifier, history=False)
        assessment = body["assessment"]
        require_version(body["copy"], payload.version)
        selector = payload.model_dump()
        rubric = verification_scope(assessment, payload.question, payload.criterion_id)
        blocker = None
        try:
            plan(store, conn, identifier, source={"kind": "verify", **selector}, body=body)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            blocker = error.detail
        return {"verification": verification_metadata(selector, payload.version, assessment["version"]),
                "criteria": [item["id"] for item in rubric], "blocker": blocker}


def validate_verification_fields(payload):
    if payload.kind == "feedback" and (payload.provider != "openai" or payload.question is not None
                                       or getattr(payload, "page_id", None) is not None):
        raise HTTPException(422, "Les propositions pédagogiques API portent sur la copie entière.")
    if payload.kind == "verify":
        if not payload.question or not payload.verification_reason or getattr(payload, "page_id", None) is not None:
            raise HTTPException(422, "Choisissez la question et le motif de la seconde analyse.")
    elif payload.verification_reason is not None or payload.criterion_id is not None:
        raise HTTPException(422, "Le motif et le critère ciblé sont réservés à la seconde analyse.")


def verification_token(identifier, payload, prepared, stamp):
    return hashlib.sha256(dump([identifier, payload.provider, payload.model, payload.estimate,
                                stamp, prepared]).encode()).hexdigest()


def api_preflight_token(store, values, figures, nonce):
    record = "api-preflight.json"
    try:
        secret = load_record(store.config, record).get("secret")
        if secret is None:
            with record_lock(store.config, record):
                secret = load_record(store.config, record).get("secret")
                if secret is None:
                    secret = token_hex(32)
                    save_record(store.config, record, {"secret": secret})
    except ProviderError as error:
        raise provider_exception(error) from None
    seal = dump(["openai-preflight.v1", figures["version"], figures["limit"], figures["used"], figures["reserved"], nonce, values])
    return hmac.digest(secret.encode(), seal.encode(), "sha256").hex()


def issued_api_preflight(conn, token, *, issue=False, reused_jobs=()):
    reused = {row["id"] for row in reused_jobs}
    key = "openai.preflights"
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    tokens = load(row[0]) if row else []
    if issue:
        # A job selected for reuse must never turn into a new send under this preview.
        record = {"token": token, "reused": sorted(reused)} if reused else token
        tokens = [*tokens[-63:], record]
    else:
        for index, record in enumerate(tokens):
            if record == token or isinstance(record, dict) and record.get("token") == token:
                if isinstance(record, dict) and not set(record["reused"]).issubset(reused):
                    raise HTTPException(409, "La tâche prévue pour cette analyse a changé. Préparez un nouvel aperçu.")
                tokens.pop(index)
                break
        else:
            raise HTTPException(409, "L’aperçu enregistré n’est plus disponible. Préparez-en un nouveau.")
    conn.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, dump(tokens)))


def api_scope(conn, assessment):
    workspace = one(conn, """SELECT w.id,w.name FROM workspace w JOIN school_group g ON g.workspace_id=w.id
                          WHERE g.id=?""", (assessment["group_id"],))
    return {"workspace": workspace, "assessment": {key: assessment[key] for key in ("id", "title", "version")}}


def api_plan(store, conn, identifier, source, body):
    copy, assessment = body["copy"], body["assessment"]
    if not copy["student_id"]:
        raise HTTPException(409, "Attribution de la copie non confirmée.")
    if copy["attendance"] != "present":
        raise HTTPException(409, "La situation de présence ne permet pas cette analyse.")
    kind = source["kind"]
    if kind in {"grade", "feedback", "verify"} and copy.get("variant_needs_review"):
        raise HTTPException(409, "Confirmez les conditions de la variante avant cette analyse.")
    if kind in {"read", "grade"} and copy["finalized"]:
        raise HTTPException(409, "Cette copie possède déjà une validation.")
    prepared = plan(store, conn, identifier, source=source, body=body)
    data = prepared["payload"]
    if kind == "grade":
        references = data.get("question_references") or [data]
        if any(not reference.get("reference", "").strip() or
               not (reference.get("statement") or reference.get("subject") or "").strip() for reference in references):
            raise HTTPException(409, "Renseignez le sujet et le corrigé du périmètre choisi.")
    conditions = conditions_for(conn, assessment["id"], copy["student_id"])
    regions = data.get("observations", []) if kind == "feedback" else data.get("regions", [])
    page_ids = data.get("page_ids", [])
    page_set = set(page_ids)
    pages = {str(page["id"]): page for page in body["pages"]}
    visuals = data.get("visual_evidence", [])
    image_sizes = [(page["width"], page["height"]) for identifier_, page in pages.items() if identifier_ in page_set]
    for evidence in visuals:
        page = pages[evidence["page_id"]]
        image_sizes.append(crop_size(evidence["box"], page["width"], page["height"]))
    details = {"copy_id": identifier, "copy_version": copy["version"], "reference_version": assessment["version"],
               "condition_version": conditions["version"], "variant": assessment["variant"],
               "operation": kind, "reserve": dollars(micro(source["estimate"])),
               "page_ids": page_ids, "region_ids": list(dict.fromkeys(
                   region["region_id"] if kind == "feedback" else region["id"] for region in regions)),
               "criteria": prepared["criterion_ids"], "pricing": api_quote(source["model"], kind, data, image_sizes)}
    if structured_grade(kind, data):
        details["qualification"] = f"{kind}_structured"
    if visuals:
        details["visual_evidence"] = visuals
    if prepared.get("visual_review_criteria"):
        details["visual_review_criteria"] = prepared["visual_review_criteria"]
    if prepared.get("reference_review_criteria"):
        details["reference_review_criteria"] = prepared["reference_review_criteria"]
    if kind == "verify":
        details["verification"] = verification_metadata(prepared["selector"], copy["version"], assessment["version"])
    try:
        fingerprint = preflight_request_fingerprint(store, source["model"], kind, prepared)
    except (OSError, DocumentError) as error:
        raise HTTPException(409, "Une page du prévol est illisible. Vérifiez la copie.") from error
    except ProviderError as error:
        raise provider_exception(error) from None
    return {**prepared, "strict_copy_version": True, "request_sha256": fingerprint}, details


def api_preflight_blocker(status, payload, account, figures, estimate, costs=(), *, requires_vision=False, qualification=None):
    if not account["stamp"] or (qualification or payload.kind) not in status.get(payload.model, {}):
        if qualification:
            return "Qualifiez le traitement de barème JSON pour ce projet et ce modèle dans Paramètres."
        return "Ce compte ou ce modèle n’est pas qualifié pour le traitement choisi."
    if requires_vision and "read" not in status.get(payload.model, {}):
        return "Qualifiez la vision de ce modèle avant de transmettre les extraits, ou choisissez une question indépendante sans image."
    reserve = micro(payload.estimate)
    if reserve <= 0 or estimate > micro(figures["remaining"]):
        return "Vérifiez le plafond et le montant prévu pour ce lot."
    if any(cost is not None and micro(cost) > reserve for cost in costs):
        return "Le montant prévu par opération doit couvrir son coût estimé."
    return None


def assistance_reservations(conn, payload, plans, stamp, figures):
    """Exclude only the matching assistance jobs' own movements when sealing the budget."""
    if payload.provider != "openai" or not stamp:
        return {}, figures
    plans = dict(plans)
    rows = conn.execute("""SELECT * FROM job AS j WHERE provider='openai' AND kind=? AND model=?
        AND target IN (SELECT value FROM json_each(?))
        AND (state IN ('queued','running','pausing','paused','cancelling')
             OR (kind='feedback' AND state='awaiting_review' AND NOT EXISTS (
                 SELECT 1 FROM audit WHERE kind='feedback_api_review' AND entity=j.target
                 AND json_extract(data,'$.job_id')=j.id)))
        ORDER BY id DESC""", (payload.kind, payload.model, dump(list(plans))))
    matched = {}
    for row in rows:
        entry = load(row["payload"])
        if row["target"] in matched or not entry.get("identity") or account_stamp(entry["identity"]) != stamp:
            continue
        recorded = entry.get("plan", {})
        current = plans[row["target"]]
        # Historical authorizations sealed the teaching plan before the full request hash was added.
        if "request_sha256" not in recorded:
            current = {key: value for key, value in current.items() if key != "request_sha256"}
        if recorded == current:
            matched[row["target"]] = dict(row)
    reserved = sum(row["estimate"] for row in matched.values() if row["state"] != "awaiting_review")
    charged = sum(row["charged"] for row in matched.values())
    return matched, {**figures, "reserved": dollars(micro(figures["reserved"]) - reserved),
                     "used": dollars(micro(figures["used"]) - charged)}


def public_preflight_copy(details, matched):
    existing = matched.get(details["copy_id"])
    if existing is None:
        return details
    return {**{key: value for key, value in details.items() if key != "pricing"},
            "reserve": "0", "reused_job_id": existing["id"]}


def copy_preflight_values(identifier, payload, prepared, details, stamp, scope):
    return ["copy", identifier, payload.model_dump(exclude={"preview_token", "account_stamp"}),
            prepared, details, stamp, scope]


@router.post("/copies/{identifier}/jobs/preview")
def preview_job(request: Request, identifier: int, payload: JobInput):
    validate_verification_fields(payload)
    store = request.app.state.store
    with store.transaction(write=payload.provider == "openai") as conn:
        copy = get_copy(conn, identifier)
        assert_circuit_non_actif(conn, copy["assessment_id"])
        require_version(copy, payload.version)
        api_selected = payload.provider == "openai"
        source = payload.model_dump()
        if api_selected:
            body = current(conn, identifier, history=False)
            prepared, details = api_plan(store, conn, identifier, source, body)
        else:
            prepared = plan(store, conn, identifier, source=source)
        if payload.plan_trial:
            validate_limited_job(store, conn, identifier, payload, prepared)
        account = preview_account(store, payload.provider)
        verification = {}
        if payload.kind == "verify":
            verification = {"verification": verification_metadata(prepared["selector"], prepared["copy_version"],
                                                                 prepared["reference_version"])}
        figures = budget(conn)
        if api_selected:
            scope = api_scope(conn, body["assessment"])
            nonce = token_hex(16)
            values = copy_preflight_values(identifier, payload, prepared, details, account["stamp"], scope)
            status = provider_status(store.config)["openai"]["qualified"]
            cost = details["pricing"]["cost_usd"]
            matched, seal_budget = assistance_reservations(conn, payload, [(identifier, prepared)], account["stamp"], figures)
            sends = 0 if matched else 1
            token = nonce + api_preflight_token(store, values, seal_budget, nonce)
            issued_api_preflight(conn, token, issue=True, reused_jobs=matched.values())
            verification.update({"scope": scope, "planned": [public_preflight_copy(details, matched)], "maximum_sends": sends,
                                 "cost_estimate": cost if sends else "0",
                                 "preview_token": token,
                                 "send_blocker": api_preflight_blocker(status, payload, account, figures,
                                                                      sends * micro(payload.estimate), [cost] if sends else [],
                                                                      requires_vision=bool(details.get("visual_evidence")),
                                                                      qualification=details.get("qualification"))})
        elif payload.kind == "verify":
            verification["preview_token"] = verification_token(identifier, payload, prepared, account["stamp"])
        return {"kind": payload.kind, "provider": payload.provider, "model": payload.model, "pages": len(prepared["images"]),
                "payload": prepared["payload"], "criteria": prepared["criterion_ids"], "estimate": "0" if verification.get("maximum_sends") == 0 else payload.estimate,
                "budget": figures, "tasks": 1, "account": account,
                "data_categories": data_categories(payload.kind, bool(prepared["payload"].get("visual_evidence"))), **verification}


def validate_limited_job(store, conn, identifier, payload, prepared):
    from .grading import decimal
    trial = plan_trial.configuration(conn)
    if trial is None or payload.provider != "chatgpt" or decimal(payload.estimate) != 0:
        raise HTTPException(409, "L’essai exige la connexion ChatGPT sélectionnée et zéro dollar réservé.")
    identity = connected_identity(store, "chatgpt")
    plan_trial.validate_scope(conn, trial, identifier, payload.provider, payload.model, identity, payload.kind, prepared)
    return {"identity": identity, "plan": prepared, "plan_trial": trial["id"]}


@router.post("/copies/{identifier}/jobs", status_code=202)
def copy_job(request: Request, identifier: int, payload: JobInput, key: MutationKey = None):
    validate_verification_fields(payload)
    store = request.app.state.store
    mutation = Mutation.for_request(key, ["copy-jobs", identifier], payload.model_dump(), "job")
    if payload.plan_trial:
        with store.transaction(write=True) as conn:
            assert_ancienne_copie(conn, identifier)
            previous = replay_job(conn, mutation)
            if previous is not None:
                return previous
            require_version(get_copy(conn, identifier), payload.version)
            prepared = plan(store, conn, identifier, source=payload.model_dump())
            entry = validate_limited_job(store, conn, identifier, payload, prepared)
            job = enqueue(conn, payload.kind, identifier, entry, "chatgpt", payload.model, "0")
            mutation.record(conn, job["id"])
            return job
    api_selected = payload.provider == "openai"
    explicit = mutation
    if api_selected:
        mutation = Mutation.for_request(payload.preview_token, ["copy-jobs", identifier], payload.model_dump(), "job")
    with store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        previous = replay_job(conn, explicit) or replay_job(conn, mutation)
        if previous is not None:
            if explicit != mutation and explicit.replay(conn) is None:
                explicit.record(conn, previous["id"])
            return previous
        if payload.provider == "chatgpt" and plan_trial.configuration(conn):
            raise HTTPException(409, "Sélectionnez le mode d’essai sur l’une des deux copies imprimées autorisées.")
        identity = verify_account(store, payload)
        qualified = provider_status(store.config)[payload.provider]["qualified"].get(payload.model, {})
        if not api_selected and payload.kind not in qualified:
            raise HTTPException(409, "Qualifiez ce modèle pour ce traitement sur les données fictives.")
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        manifest = {"identity": identity}
        matched = {}
        if api_selected:
            token = payload.preview_token
            stamp = account_stamp(identity)
            if not token or len(token) != 96 or payload.account_stamp != stamp:
                raise HTTPException(409, "Préparez et confirmez l’aperçu de l’envoi pour cette copie.")
            body = current(conn, identifier, history=False)
            scope = api_scope(conn, body["assessment"])
            entry, details = api_plan(store, conn, identifier, payload.model_dump(), body)
            if details.get("qualification", payload.kind) not in qualified:
                raise HTTPException(409, "Qualifiez ce modèle pour ce traitement sur les données fictives.")
            if details.get("visual_evidence") and "read" not in qualified:
                raise HTTPException(409, "Le modèle n’est pas qualifié pour recevoir des extraits d’image.")
            values = copy_preflight_values(identifier, payload, entry, details, stamp, scope)
            nonce = token[:32]
            matched, seal_budget = assistance_reservations(conn, payload, [(identifier, entry)], stamp, budget(conn))
            if not hmac.compare_digest(api_preflight_token(store, values, seal_budget, nonce), token[32:]):
                raise HTTPException(409, "Le périmètre ou le plafond a changé. Préparez un nouvel aperçu.")
            issued_api_preflight(conn, token, reused_jobs=matched.values())
            manifest.update(single_send=True, preview_nonce=nonce, pricing=details["pricing"])
        else:
            entry = plan(store, conn, identifier, source=payload.model_dump())
        if payload.kind == "verify" and not api_selected:
            stamp = account_stamp(identity)
            if (payload.account_stamp != stamp or
                    payload.preview_token != verification_token(identifier, payload, entry, stamp)):
                raise HTTPException(409, "Préparez et confirmez l’aperçu du périmètre et du compte sélectionnés.")
        if identifier in matched:
            job = job_public(matched[identifier])
        else:
            job = enqueue(conn, payload.kind, identifier, {**manifest, "plan": entry},
                          payload.provider, payload.model, payload.estimate)
        mutation.record(conn, job["id"])
        if explicit != mutation:
            explicit.record(conn, job["id"])
        return job


def batch_plans(store, conn, assessment_id, payload):
    validate_verification_fields(payload)
    assessment = get_assessment(conn, assessment_id)
    review = payload.kind == "verify"
    api_selected = payload.provider == "openai"
    if review:
        verification_scope(assessment, payload.question, payload.criterion_id)
    if len({item.copy_id for item in payload.entries}) != len(payload.entries):
        raise HTTPException(422, "Une copie figure plusieurs fois dans le lot.")
    jobs, excluded, planned = [], [], []
    selector = payload.model_dump(exclude={"entries", "account_stamp", "preview_token", "preview_nonce"})
    for item in payload.entries:
        copy = get_copy(conn, item.copy_id)
        if copy["assessment_id"] != assessment_id:
            raise HTTPException(422, "Une copie du lot provient d’une autre évaluation.")
        require_version(copy, item.version)
        try:
            if review and copy["attendance"] != "present":
                raise HTTPException(409, "La situation de présence ne permet pas cette analyse.")
            if api_selected:
                body = current(conn, item.copy_id, history=False)
                entry, details = api_plan(store, conn, item.copy_id, selector, body)
                planned.append(details)
            else:
                entry = plan(store, conn, item.copy_id, source=selector)
        except HTTPException as error:
            if not (review or api_selected) or error.status_code != 409:
                raise
            excluded.append({"copy_id": item.copy_id, "reason": error.detail})
            continue
        jobs.append((item.copy_id, entry))
        if review and not api_selected:
            conditions = conditions_for(conn, assessment_id, copy["student_id"])
            planned.append({"copy_id": item.copy_id, "condition_version": conditions["version"],
                            "variant": assessment["variant"], "criteria": entry["criterion_ids"],
                            "verification": verification_metadata(entry["selector"], item.version, assessment["version"])})
    return jobs, planned, excluded


def batch_token(store, identifier, payload, stamp, plans, planned, excluded, nonce, figures, scope):
    if payload.provider == "openai":
        values = ["batch", identifier, payload.model_dump(exclude={"preview_token", "account_stamp", "preview_nonce"}),
                  plans, planned, excluded, stamp, scope]
        return api_preflight_token(store, values, figures, nonce)
    return hashlib.sha256(dump([identifier, nonce, payload.provider, payload.model, payload.estimate, stamp,
                                plans, planned, excluded]).encode()).hexdigest()


@router.post("/assessments/{identifier}/jobs/preview")
def batch_preview(request: Request, identifier: int, payload: BatchJob):
    store = request.app.state.store
    with store.transaction(write=payload.provider == "openai") as conn:
        assert_circuit_non_actif(conn, identifier)
        jobs, planned, excluded = batch_plans(store, conn, identifier, payload)
        account = preview_account(store, payload.provider)
        api_selected = payload.provider == "openai"
        figures = budget(conn)
        matched, seal_budget = assistance_reservations(conn, payload, jobs, account["stamp"], figures)
        sends = len(jobs) - len(matched)
        estimate = micro(payload.estimate) * sends
        result = {"tasks": len(jobs), "pages": sum(len(entry["images"]) for _, entry in jobs),
                  "criteria": sum(len(entry["criterion_ids"]) for _, entry in jobs), "provider": payload.provider,
                  "model": payload.model, "estimate": dollars(estimate), "budget": figures,
                  "account": account, "data_categories": data_categories(payload.kind, any(
                      item.get("visual_evidence") for item in planned))}
        if payload.kind == "verify" or api_selected:
            nonce = uuid4().hex
            qualified = provider_status(store.config)[payload.provider]["qualified"]
            costs = [item["pricing"]["cost_usd"] for item in planned if item["copy_id"] not in matched] if api_selected else []
            blocker = ("Le lot d’essai autorise seulement les deux imprimés individuels."
                       if payload.provider == "chatgpt" and plan_trial.configuration(conn)
                       else api_preflight_blocker(qualified, payload, account, figures, estimate, costs,
                                                  requires_vision=any(item.get("visual_evidence") for item in planned),
                                                  qualification=next((item["qualification"] for item in planned
                                                                      if item.get("qualification")), None)))
            scope = api_scope(conn, get_assessment(conn, identifier)) if api_selected else None
            selected = dump([item.copy_id for item in payload.entries])
            unselected = all_rows(conn, """SELECT id AS copy_id FROM submission WHERE assessment_id=?
                           AND id NOT IN (SELECT value FROM json_each(?)) ORDER BY id""", (identifier, selected))
            result.update({"planned": [public_preflight_copy(item, matched) for item in planned], "excluded": excluded + [
                {**item, "reason": "Copie non sélectionnée."} for item in unselected],
                "maximum_sends": sends, "preview_nonce": nonce,
                "preview_token": batch_token(store, identifier, payload, account["stamp"], jobs, planned, excluded, nonce,
                                             seal_budget, scope),
                "send_blocker": blocker})
            if scope:
                issued_api_preflight(conn, result["preview_token"], issue=True, reused_jobs=matched.values())
                result["scope"] = scope
                result["cost_estimate"] = (dollars(sum(micro(cost) for cost in costs))
                                           if jobs and None not in costs else None)
        return result


@router.post("/assessments/{identifier}/jobs", status_code=202)
def batch_enqueue(request: Request, identifier: int, payload: BatchJob, key: MutationKey = None):
    store = request.app.state.store
    api_selected = payload.provider == "openai"
    scope, values = ["batch-jobs", identifier], payload.model_dump()
    with store.transaction(write=True) as conn:
        assert_circuit_non_actif(conn, identifier)
        guarded = payload.kind == "verify" or api_selected
        mutation = Mutation.for_request(payload.preview_token if guarded else key, scope, values, "batch")
        explicit = Mutation.for_request(key, scope, values, "batch") if key and key != payload.preview_token else mutation
        previous = replay_batch(conn, explicit) or replay_batch(conn, mutation)
        if previous is not None:
            if explicit != mutation and explicit.replay(conn) is None:
                record_batch(conn, explicit, previous["jobs"])
            return previous
        if payload.provider == "chatgpt" and plan_trial.configuration(conn):
            raise HTTPException(409, "Les deux copies imprimées de l’essai se traitent individuellement.")
        identity = verify_account(store, payload)
        if guarded and (not payload.preview_token or not payload.preview_nonce or not payload.account_stamp):
            raise HTTPException(409, "Préparez et confirmez l’aperçu de l’envoi pour ce lot.")
        qualified = provider_status(store.config)[payload.provider]["qualified"].get(payload.model, {})
        plans, planned, excluded = batch_plans(store, conn, identifier, payload)
        qualification = next((item["qualification"] for item in planned if item.get("qualification")), payload.kind)
        if qualification not in qualified:
            raise HTTPException(409, "Qualifiez ce modèle pour le traitement choisi.")
        if any(item.get("visual_evidence") for item in planned) and "read" not in qualified:
            raise HTTPException(409, "Le modèle n’est pas qualifié pour recevoir des extraits d’image.")
        matched = {}
        if guarded:
            matched, seal_budget = assistance_reservations(conn, payload, plans, account_stamp(identity), budget(conn))
            scope = api_scope(conn, get_assessment(conn, identifier)) if api_selected else None
            expected = batch_token(store, identifier, payload, account_stamp(identity), plans, planned, excluded,
                                   payload.preview_nonce, seal_budget, scope)
            if not plans or not hmac.compare_digest(payload.preview_token, expected):
                raise HTTPException(409, "Le périmètre ou le plafond a changé. Préparez un nouvel aperçu.")
            if api_selected:
                issued_api_preflight(conn, payload.preview_token, reused_jobs=matched.values())
        sealed = {"single_send": True, "batch_preview": payload.preview_nonce} if guarded else {}
        pricing = {item["copy_id"]: item["pricing"] for item in planned} if api_selected else {}
        jobs = []
        for copy_id, entry in plans:
            if copy_id in matched:
                jobs.append(job_public(matched[copy_id]))
            else:
                manifest = {"identity": identity, "plan": entry, **sealed}
                if api_selected:
                    manifest["pricing"] = pricing[copy_id]
                jobs.append(enqueue(conn, payload.kind, copy_id, manifest, payload.provider, payload.model, payload.estimate))
        record_batch(conn, mutation, jobs)
        if explicit != mutation:
            record_batch(conn, explicit, jobs)
        return {"jobs": jobs}


@router.post("/copies/{identifier}/read-local", status_code=202)
def read_local(request: Request, identifier: int, payload: LocalRead, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["read-local", identifier], payload.model_dump(), "job")
    with request.app.state.store.transaction(write=True) as conn:
        assert_ancienne_copie(conn, identifier)
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        if not local_ocr_available():
            raise HTTPException(503, "Installez Tesseract et son dictionnaire français (tesseract-ocr-fra).")
        copy = get_copy(conn, identifier)
        require_version(copy, payload.version)
        page = page_record(conn, payload.page_id)
        if page["copy_id"] != identifier:
            raise HTTPException(422, "Cette page ne fait pas partie de la copie.")
        assessment = get_assessment(conn, copy["assessment_id"])
        job = enqueue(conn, "read_local", identifier, {"page_id": page["id"], "plan": {
            "copy_version": copy["version"], "reference_version": assessment["version"],
            "payload": {"page_ids": [str(page["id"])],
                        "question_ids": sorted({entry["question"] for entry in assessment["rubric"]})}
        }})
        mutation.record(conn, job["id"])
        return job


@router.put("/budget")
def update_budget(request: Request, payload: BudgetInput):
    with request.app.state.store.transaction(write=True) as conn:
        return set_budget(conn, payload.limit, expected_version=payload.version, api_explicit=payload.provider == "openai")


@router.get("/jobs")
def jobs(request: Request):
    from .jobs import held_for_preflight, restored_provider_jobs

    with request.app.state.store.transaction() as conn:
        held = restored_provider_jobs(conn)
        return [{**job_public(row), "restored_provider_hold": held_for_preflight(row, held)} for row in all_rows(conn, """SELECT * FROM job
            WHERE kind NOT IN ('pap_import','pap_ocr','circuit_verify_blind','circuit_verify_qualification')
            ORDER BY id DESC LIMIT 300""")]


@router.get("/jobs/{identifier}/receipts")
def receipt_list(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        job = public_task_row(conn, identifier)
        events = all_rows(conn, "SELECT data FROM audit WHERE kind='provider_attempt' AND entity=? ORDER BY id",
                          (identifier,))
        started = conn.execute("""SELECT date,data FROM audit WHERE kind='plan_trial_attempt_started'
                                  AND entity=? ORDER BY id DESC LIMIT 1""", (identifier,)).fetchone()
    receipts = [load(event["data"]) for event in events]
    if started and not any(item.get("plan_trial_attempt") for item in receipts):
        marker = load(started["data"])
        receipts.append({"date": started["date"], "attempt": job["attempt"], "provider": job["provider"],
                         "model": job["model"], "status": job["state"], "request_id": None, "response_id": None,
                         "http_status": None, "consumption": None,
                         "schema_validation": "non attestée", "business_validation": "non attestée",
                         "local_reserved_estimate": "0", "billed_cost": None, "account_balance": None,
                         "plan_trial_attempt": marker["attempt_number"], "billing_basis": "forfait inclus attesté"})
    return {"job_id": identifier, "receipts": receipts}


@router.get("/jobs/{identifier}")
def get_job(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        row = public_task_row(conn, identifier)
        metadata = {}
        if row["kind"] == "verify":
            prepared = load(row["payload"]).get("plan", {})
            selector = prepared.get("selector", {})
            if selector.get("verification_reason"):
                metadata["verification"] = verification_metadata(selector, prepared["copy_version"],
                                                                  prepared["reference_version"])
        return {**job_public(row), "events": all_rows(conn, "SELECT state,date FROM job_event WHERE job_id=? ORDER BY id",
                                                    (identifier,)), **metadata}


@router.post("/jobs/{identifier}/control")
def control_job(request: Request, identifier: int, payload: Control, key: MutationKey = None):
    mutation = Mutation.for_request(key, ["job-control", identifier], payload.model_dump(), "job")
    with request.app.state.store.transaction(write=True) as conn:
        current_job = public_task_row(conn, identifier)
        if payload.action in {"resume", "retry"} and current_job["kind"] in LEGACY_ASSISTANCE:
            target = conn.execute("SELECT assessment_id FROM submission WHERE id=?", (current_job["target"],)).fetchone()
            if target:
                assert_circuit_non_actif(conn, target["assessment_id"])
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        job = control(conn, identifier, payload.action, payload.priority)
        mutation.record(conn, job["id"])
        return job


@router.get("/health")
def health(request: Request):
    store = request.app.state.store
    with store.transaction() as conn:
        stamp = conn.execute("SELECT value FROM settings WHERE key='worker_heartbeat'").fetchone()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    return {"status": "ok", "version": VERSION, "migration": version,
            "worker": bool(stamp and time.time() - float(stamp["value"]) < 20),
            "disk_free": shutil.disk_usage(store.root).free, "import_limits": limits(), "isolation": isolation_available(),
            "local_ocr": local_ocr_available()}
