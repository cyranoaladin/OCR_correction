"""Bounded fictitious Responses requests, independent of the historical ChatGPT trial."""

from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from . import api_qualification_fixtures as fixtures
from .api_pricing import api_quote
from .idempotency import Mutation, MutationKey, record_batch, replay_batch
from .jobs import budget, dollars, enqueue, job_public, micro, set_budget
from .operations import connected_identity, preview_account
from .providers import API_MAX_OUTPUT_TOKENS, ProviderError, _qualified, record_qualification
from .store import all_rows, dump, load, one

router = APIRouter(prefix="/providers/openai/qualification")
CASES = tuple((kind, fixture) for fixture in ("math", "python") for kind in ("read", "grade")) + (
    ("feedback", "python-partial"),)
QualificationCampaign = Literal["core", "verification", "structured"]
CAMPAIGN_CASES = {"core": CASES, "verification": (("verify", fixtures.VERIFY_FIXTURE),),
                  "structured": (("grade", fixtures.STRUCTURED_FIXTURE), ("verify", fixtures.STRUCTURED_FIXTURE))}
ACTIVE = {"queued", "running", "pausing", "paused", "cancelling"}
PREVIEW_KEY = "qualification.openai.preview"


class QualificationBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=r"^[A-Za-z0-9_.:/-]{1,160}$")
    ceiling: str = Field(pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,2})?$")
    allowance: str = Field(pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,2})?$")
    campaign: QualificationCampaign = "core"


class QualificationStart(QualificationBudget):
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


def session(request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"same-site", "cross-site"}:
        raise HTTPException(403, "Ouvrez les paramètres de qualification depuis l’Atelier local.")


def preview_key(campaign):
    return PREVIEW_KEY if campaign == "core" else f"{PREVIEW_KEY}.{campaign}"


def campaign_rows(conn, run=None, *, campaign="core"):
    if run is None:
        latest = conn.execute("""SELECT json_extract(payload,'$.api_qualification_run') FROM job
            WHERE provider='openai' AND json_type(payload,'$.api_qualification_run') IS NOT NULL
            AND COALESCE(json_extract(payload,'$.qualification_campaign'), 'core')=?
            ORDER BY id DESC LIMIT 1""", (campaign,)).fetchone()
        if latest is None:
            return []
        run = latest[0]
    rows = all_rows(conn, """SELECT * FROM job WHERE provider='openai'
        AND json_extract(payload,'$.api_qualification_run')=? ORDER BY id""", (run,))
    if not rows:
        return rows
    reused = load(rows[0]["payload"]).get("qualification_reused_jobs", [])
    return rows + all_rows(conn, "SELECT * FROM job WHERE id IN (SELECT value FROM json_each(?))", (dump(reused),))


def reviewed_fixtures(conn, identity, model, manifests):
    by_capability = {}
    rows = all_rows(conn, """SELECT id, payload, result FROM job WHERE provider='openai' AND model=?
        AND state='succeeded' AND json_extract(payload,'$.identity')=?
        AND json_type(payload,'$.api_qualification_run') IS NOT NULL
        AND json_extract(result,'$.pedagogical_validated')=1 ORDER BY id DESC""", (model, identity))
    for row in rows:
        entry = load(row["payload"])
        case = entry["kind"], entry["fixture"]
        if case in manifests and entry.get("fixture_manifest") == manifests[case]:
            reported = load(row["result"]).get("model")
            if reported:
                by_capability.setdefault(entry["kind"], {}).setdefault(reported, {}).setdefault(case, row["id"])
    reviewed = {}
    for snapshots in by_capability.values():
        # Prefer a complete pair, then the most recently reported model for that capability.
        reviewed.update(max(snapshots.values(), key=len))
    return reviewed


def quote(conn, store, data, nonce):
    ceiling = micro(data.ceiling)
    allowance = micro(data.allowance)
    if not 0 < ceiling <= 5_000_000:
        raise HTTPException(422, "Choisissez un plafond de qualification entre 0,01 et 5 USD.")
    if not 0 < allowance <= ceiling:
        raise HTTPException(422, "Prévoyez un montant supérieur à zéro pour l’essai, dans le plafond choisi.")
    identity = connected_identity(store, "openai")
    figures = budget(conn)
    cases = CAMPAIGN_CASES[data.campaign]
    manifests = {(kind, fixture): fixtures.fixture_manifest(fixture, kind) for kind, fixture in cases}
    reviewed = reviewed_fixtures(conn, identity, data.model, manifests)
    remaining = [case for case in cases if case not in reviewed]
    if not remaining:
        allowance = 0
    committed = micro(figures["used"]) + micro(figures["reserved"])
    if remaining and ceiling < committed + allowance:
        raise HTTPException(409, "Le plafond choisi ne couvre plus les réserves et la consommation locale.")
    partition, remainder = divmod(allowance, max(1, len(remaining)))
    reserves = [partition + (position < remainder) for position in range(len(remaining))]
    plans = [manifests[case] for case in remaining]
    reused = [{"kind": kind, "fixture": fixture, "job_id": identifier,
               "case": fixtures.case_details(manifests[kind, fixture])}
              for (kind, fixture), identifier in reviewed.items()]
    operations = []
    for (kind, fixture), amount, plan in zip(remaining, reserves, plans, strict=True):
        price = api_quote(data.model, kind, plan["payload"], [(1200, 480)] if kind == "read" else [])
        detail = fixtures.case_details(plan)
        if kind == "grade" and data.campaign == "core":
            detail["review"]["before"] += " La comparaison locale de la lecture avec le témoin doit également réussir."
        operations.append({"kind": kind, "fixture": fixture, "reserve": dollars(amount), "maximum_images": int(kind == "read"),
                           "dependency": f"read:{fixture}" if kind == "grade" and data.campaign == "core" else None,
                           "pricing": price, "case": detail})
    costs = [step["pricing"]["cost_usd"] for step in operations]
    blocker = ("Le montant prévu par opération doit couvrir son coût estimé. Ajustez le montant total et préparez un nouvel aperçu."
               if any(cost is not None and micro(cost) > amount for cost, amount in zip(costs, reserves, strict=True)) else None)
    estimated = dollars(sum(micro(value) for value in costs)) if all(cost is not None for cost in costs) else None
    stamp = sha256(dump([data.campaign, data.model, ceiling, allowance, figures, identity, nonce, plans, reused,
                         operations]).encode()).hexdigest()
    account = preview_account(store, "openai")
    return {
        "token": stamp, "nonce": nonce, "model": data.model, "account": account["label"],
        "campaign": data.campaign, "nominal_operations": len(cases),
        "ceiling": dollars(ceiling), "reserve": dollars(sum(reserves)), "budget_version": figures["version"],
        "max_sends": len(remaining), "max_output_tokens_per_request": API_MAX_OUTPUT_TOKENS,
        "operations": operations, "reused": reused, "estimated_cost": estimated, "send_blocker": blocker,
        "current_budget": figures,
    }, identity, plans


def recover_reviewed_capabilities(conn, store, data, identity, reused):
    structured = data.campaign == "structured"
    cases = CAMPAIGN_CASES[data.campaign]
    available = _qualified(store.config, identity).get(data.model, {})
    proofs = {(item["kind"], item["fixture"]): item["job_id"] for item in reused}
    for kind in dict.fromkeys(kind for kind, _ in cases):
        capability = f"{kind}_structured" if structured else kind
        expected = [case for case in cases if case[0] == kind]
        if capability in available or any(case not in proofs for case in expected):
            continue
        found = [load(one(conn, "SELECT result FROM job WHERE id=?", (proofs[case],))["result"]) for case in expected]
        try:
            record_qualification(store.config, "openai", data.model, kind, found[-1], identity,
                                 structured=structured)
        except ProviderError:
            # Le projet a pu changer entre le contrôle de ses reçus et l’écriture de l’attestation.
            continue


@router.get("/support/{fixture}/{digest}")
def qualification_support(request: Request, fixture: Literal["math", "python"], digest: str):
    session(request)
    _, (image,) = fixtures.fixture_inputs(fixture, "read")
    if sha256(image).hexdigest() != digest:
        raise HTTPException(404, "Cette version du support est indisponible. Actualisez l’aperçu.")
    return Response(image, media_type="image/jpeg")


@router.post("/preview")
def preview(request: Request, data: QualificationBudget):
    session(request)
    store = request.app.state.store
    with store.transaction(write=True) as conn:
        prepared, identity, _ = quote(conn, store, data, uuid4().hex)
        recover_reviewed_capabilities(conn, store, data, identity, prepared["reused"])
        conn.execute("""INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                     (preview_key(data.campaign), dump(prepared)))
        return prepared


@router.post("", status_code=202)
def launch(request: Request, data: QualificationStart, key: MutationKey = None):
    session(request)
    store = request.app.state.store
    command = data.model_dump(exclude_defaults=True)
    mutation = Mutation.for_request(data.token, "openai-fixture-campaign", command, "job_batch")
    explicit = (Mutation.for_request(key, "openai-fixture-campaign", command, "job_batch")
                if key is not None and key != data.token else mutation)
    saved_preview = preview_key(data.campaign)
    with store.transaction(write=True) as conn:
        previous = replay_batch(conn, explicit) or replay_batch(conn, mutation)
        if previous is not None:
            if explicit != mutation and explicit.replay(conn) is None:
                record_batch(conn, explicit, previous["jobs"])
            return previous
        if any(row["state"] in ACTIVE for row in campaign_rows(conn, campaign=data.campaign)):
            raise HTTPException(409, "Une qualification API est déjà ouverte. Retrouvez ses résultats dans cette page.")
        previewed, identity, plans = quote(conn, store, data, data.nonce)
        stored = conn.execute("SELECT value FROM settings WHERE key=?", (saved_preview,)).fetchone()
        if not stored or load(stored["value"]) != previewed or previewed["token"] != data.token:
            raise HTTPException(409, "Le projet, le plafond ou les données de l’essai ont changé. Préparez un nouvel aperçu.")
        if not plans:
            raise HTTPException(409, "Les opérations de cet essai sont déjà vérifiées pour ce projet et ce modèle.")
        if previewed["send_blocker"]:
            raise HTTPException(409, previewed["send_blocker"])
        open_api = conn.execute("""SELECT 1 FROM job WHERE provider='openai'
            AND state IN ('queued','running','paused','pausing','cancelling') LIMIT 1""").fetchone()
        if open_api:
            raise HTTPException(409, "Terminez les traitements API ouverts avant de lancer ce lot et son nouveau plafond.")
        set_budget(conn, data.ceiling, expected_version=previewed["budget_version"], api_explicit=True)
        jobs = []
        prior = {(item["kind"], item["fixture"]): item["job_id"] for item in previewed["reused"]}
        predecessors = {fixture: job_id for (kind, fixture), job_id in prior.items() if kind == "read"}
        for step, plan in zip(previewed["operations"], plans, strict=True):
            kind, fixture = step["kind"], step["fixture"]
            entry = {"identity": identity, "fixture": fixture, "kind": kind, "api_qualification_run": data.nonce,
                     "qualification_campaign": data.campaign,
                     "fixture_manifest": plan, "single_send": True, "qualification_reused_jobs": list(prior.values()),
                     "pricing": step["pricing"], "case_review": step["case"]}
            if step["dependency"]:
                entry["qualification_read_job"] = predecessors[fixture]
            job = enqueue(conn, f"qualify_{kind}", None, entry, "openai", data.model, step["reserve"])
            if kind == "read":
                predecessors[fixture] = job["id"]
            jobs.append(job)
        conn.execute("DELETE FROM settings WHERE key=?", (saved_preview,))
        record_batch(conn, mutation, jobs)
        if explicit != mutation:
            record_batch(conn, explicit, jobs)
        return {"jobs": jobs}


@router.get("")
def latest(request: Request, campaign: QualificationCampaign = "core"):
    session(request)
    store = request.app.state.store
    with store.transaction() as conn:
        rows = campaign_rows(conn, campaign=campaign)
        if not rows:
            return {"jobs": [], "campaign": campaign}
        try:
            identity = connected_identity(store, "openai")
        except HTTPException:
            identity = None
        items = []
        for row in rows:
            entry = load(row["payload"])
            record = job_public(row)
            result = record["result"] or {}
            output = result.get("result")
            sent = conn.execute("SELECT count(*) FROM audit WHERE entity=? AND kind='api_send'", (row["id"],)).fetchone()[0]
            items.append({**{field: record[field] for field in (
                            "id", "model", "state", "attempt", "usage", "estimate", "estimated_consumption", "error",
                            "calculated_cost_usd", "consumption_unknown")},
                          "fixture": entry["fixture"], "capability": entry["kind"],
                          "attempts_sent": sent if entry.get("pricing") else None,
                          "response_id": result.get("response_id"), "request_id": result.get("request_id"),
                          "reported_model": result.get("model"),
                          "drafts": result.get("result") if entry["kind"] == "feedback" else None,
                          "case": entry.get("case_review"),
                          "observations": output.get("proposals") if entry["kind"] in {"grade", "verify"} and isinstance(output, dict) else None,
                          "verified": result.get("pedagogical_validated") is True})
        ordered_cases = CAMPAIGN_CASES[campaign]
        items.sort(key=lambda item: ordered_cases.index((item["capability"], item["fixture"])))
        return {"jobs": items, "campaign": campaign,
                "current_project": load(rows[0]["payload"])["identity"] == identity}


def mark_capabilities(conn, store, entry):
    rows = campaign_rows(conn, entry["api_qualification_run"])
    structured = entry.get("qualification_campaign") == "structured"
    cases = {"grade": 1, "verify": 1} if structured else {"read": 2, "grade": 2, "feedback": 1, "verify": 1}
    for kind, expected in cases.items():
        matching = [row for row in rows if row["kind"] == f"qualify_{kind}"]
        results = [load(row["result"]) for row in matching if row["state"] == "succeeded" and row["result"]]
        if len(results) != expected or not all(result.get("pedagogical_validated") is True for result in results):
            continue
        if len({result["model"] for result in results}) != 1:
            continue
        try:
            record_qualification(store.config, "openai", matching[0]["model"], kind, results[-1], entry["identity"],
                                 structured=structured)
        except ProviderError:
            # The receipts remain available even if a connection changed while the task was running.
            continue
