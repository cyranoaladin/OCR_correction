"""Local attestations for scoped reading policies, separate from connector probes."""

from hashlib import sha256
import importlib.metadata
from inspect import getsource
import json
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import documents, provider_payload, providers
from .provider_siwc import INDEX as CHATGPT_RECORD
from .provider_storage import INITIAL_REVISION, load_record
from .store import all_rows, dump, load, now, one


CONTENT = Literal["text", "formula", "code", "table", "graph", "figure", "mixed"]
MODEL_ID = r"^[A-Za-z0-9_.:/-]{1,160}$"


class PolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class QualificationInput(PolicyInput):
    assessment_id: int = Field(ge=1)
    content: CONTENT
    provider: Literal["openai", "chatgpt"]
    model: str = Field(pattern=MODEL_ID)
    reported_model: str = Field(pattern=MODEL_ID)
    evidence_kind: Literal["synthetic", "representative"]
    reference: str = Field(min_length=1, max_length=500)
    held_out_count: int = Field(ge=1, le=10000)
    results: str = Field(min_length=1, max_length=3000)
    teacher_attested: Literal[True]


class ActivationInput(PolicyInput):
    assessment_id: int = Field(ge=1)
    sample_percent: int = Field(ge=1, le=100)
    confirmed: Literal[True]


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def fingerprints(assessment):
    from .assistance import CRITICAL_SYMBOL, reading_signals, retain_reading_alert
    from .rubric_coherence import NUMERIC_EQUALITY, numeric_equality_holds

    prompt, output_format = provider_payload.prompt_and_format("read")
    settings = documents.limits()
    # The parser/rendering and masking implementations, their effective settings
    # and library versions can change independently of the declared prompt version.
    source = Path(documents.__file__).read_bytes()
    reading_checks = [getsource(reading_signals), getsource(retain_reading_alert), getsource(numeric_equality_holds),
                      CRITICAL_SYMBOL.pattern, CRITICAL_SYMBOL.flags, NUMERIC_EQUALITY.pattern, NUMERIC_EQUALITY.flags]
    return {"prompt": sha256(prompt.encode()).hexdigest(),
            "schema": fingerprint([output_format, provider_payload.SCHEMAS["read"].model_json_schema()]),
            "preprocessing": fingerprint([sha256(source).hexdigest(), reading_checks, settings["dpi"], settings["pixels"],
                                          importlib.metadata.version("pypdfium2"), importlib.metadata.version("Pillow")]),
            "rubric": fingerprint([assessment["subject"], assessment["reference"], assessment["rubric"],
                                   assessment.get("question_references", {}), assessment.get("rounding")])}


def account_for(store, provider):
    try:
        identity = providers.provider_identity(store.config, provider)
    except providers.ProviderError:
        identity = None
    return fingerprint(identity) if identity else None


def connection_revision(store, provider):
    file, field = (providers.API_RECORD, "revision") if provider == "openai" else (CHATGPT_RECORD, "generation")
    try:
        return load_record(store.config, file).get(field) or INITIAL_REVISION
    except providers.ProviderError:
        return "unavailable"


def assessment_scope(conn, assessment_id, workspace=None):
    from .copies import get_assessment

    row = one(conn, """SELECT g.workspace_id FROM assessment a JOIN school_group g ON g.id=a.group_id
        WHERE a.id=? AND (? IS NULL OR g.workspace_id=?)""", (assessment_id, workspace, workspace))
    return row["workspace_id"], get_assessment(conn, assessment_id)


def qualification(conn, workspace, identifier):
    return one(conn, "SELECT * FROM reading_qualification WHERE workspace_id=? AND id=?", (workspace, identifier),
               "Qualification introuvable dans cet espace.")


def qualification_view(row, assessment, comparable, account):
    stored = load(row["fingerprints"])
    changed = [key for key, value in comparable.items() if stored.get(key) != value]
    if row["profile"] != assessment["profile"]:
        changed.append("profile")
    if row["account"] != account or not account:
        changed.append("account")
    state = "synthetic" if row["evidence_kind"] == "synthetic" else "stale" if changed else "qualified"
    return {**{key: value for key, value in row.items() if key != "account"},
            "fingerprints": stored, "state": state, "changed": changed}


def reading_status(store, conn, workspace, assessment):
    matching = fingerprints(assessment)
    rows = all_rows(conn, """SELECT * FROM reading_qualification WHERE workspace_id=? AND profile=?
                             ORDER BY id DESC""", (workspace, assessment["profile"]))
    accounts = {provider: account_for(store, provider) for provider in {row["provider"] for row in rows}}
    records = [qualification_view(row, assessment, matching, accounts[row["provider"]]) for row in rows]
    policy_rows = all_rows(conn, """SELECT p.* FROM reading_policy p JOIN reading_qualification q ON q.id=p.qualification_id
        WHERE q.workspace_id=? AND q.profile=? AND p.assessment_id=? ORDER BY p.id DESC""",
        (workspace, assessment["profile"], assessment["id"]))
    by_id = {row["id"]: row for row in records}
    revisions = {provider: connection_revision(store, provider) for provider in accounts}
    policies, decided = [], set()
    for policy in policy_rows:
        record = by_id[policy["qualification_id"]]
        scope = (record["content"], record["provider"], record["model"])
        changes = list(record["changed"])
        if assessment["version"] != policy["assessment_version"]:
            changes.append("assessment_version")
        if revisions[record["provider"]] != policy["connection_revision"]:
            changes.append("connection_revision")
        state = ("stale" if policy["expired_at"] else "superseded" if scope in decided else "disabled"
                 if not policy["enabled"] else "stale" if changes else "active")
        decided.add(scope)
        changes = load(policy["expired_reasons"]) if policy["expired_reasons"] else changes
        policies.append({**policy, "state": state, "changes": changes})
    return {"full_review_default": True, "profile": assessment["profile"], "fingerprints": matching,
            "records": records, "policies": policies}


def checkpoint_expirations(conn, status):
    for policy in status["policies"]:
        if policy["state"] == "stale" and not policy["expired_at"]:
            conn.execute("UPDATE reading_policy SET expired_at=?,expired_reasons=? WHERE id=? AND expired_at IS NULL",
                         (now(), dump(policy["changes"]), policy["id"]))


def checkpoint_on_startup(store):
    with store.transaction(write=True) as conn:
        for row in all_rows(conn, """SELECT DISTINCT assessment_id FROM reading_policy
                                     WHERE enabled=1 AND expired_at IS NULL"""):
            workspace, assessment = assessment_scope(conn, row["assessment_id"])
            checkpoint_expirations(conn, reading_status(store, conn, workspace, assessment))


def create_qualification(store, conn, workspace, assessment, payload, author):
    account = account_for(store, payload.provider)
    if payload.evidence_kind == "representative" and not account:
        raise HTTPException(409, "Sélectionnez d’abord le compte ayant fourni la qualification représentative.")
    return one(conn, """INSERT INTO reading_qualification(workspace_id,assessment_id,profile,content,provider,
        model,reported_model,account,fingerprints,evidence_kind,reference,held_out_count,results,author,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
        (workspace, payload.assessment_id, assessment["profile"], payload.content, payload.provider, payload.model,
         payload.reported_model, account, dump(fingerprints(assessment)), payload.evidence_kind, payload.reference,
         payload.held_out_count, payload.results, author, now()))


def set_policy(store, conn, workspace, assessment, record_id, sample_percent, enabled, author):
    record = qualification(conn, workspace, record_id)
    view = qualification_view(record, assessment, fingerprints(assessment), account_for(store, record["provider"]))
    if enabled and view["state"] != "qualified":
        raise HTTPException(409, "Une qualification représentative attestée et compatible est requise.")
    revision = connection_revision(store, record["provider"])
    return one(conn, """INSERT INTO reading_policy(qualification_id,assessment_id,assessment_version,connection_revision,
        sample_percent,enabled,author,created_at) VALUES(?,?,?,?,?,?,?,?) RETURNING *""",
        (record_id, assessment["id"], assessment["version"], revision, sample_percent, enabled, author, now()))


class ReviewInput(PolicyInput):
    version: int = Field(ge=1)
    policy_id: int = Field(ge=1)


class ConfirmReview(ReviewInput):
    confirmed: Literal[True]
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


class ConfirmIndividually(PolicyInput):
    version: int = Field(ge=1)
    confirmed: Literal[True]


def evidence_hash(region):
    from .grading import Region

    return fingerprint(Region.model_validate(region).model_dump(exclude={"validated", "presentation"}))


def capture_origins(conn, copy_id, job_id, regions):
    conn.executemany("INSERT INTO reading_origin(copy_id,region_id,job_id,evidence_hash) VALUES(?,?,?,?)",
                     [(copy_id, item["id"], job_id, evidence_hash(item)) for item in regions])


def without_alert(region):
    return (bool(region["text"].strip()) and not region.get("issue") and not region.get("impact")
            and not any(region.get(key) for key in (
                "doubt_signals", "unreadable", "contradiction", "alternatives", "presentation_disputed",
                "margin", "crossed_out", "continued", "continuation", "arrow_to", "checked_box", "draft"
            )))


def review_preview(store, conn, copy_id, payload, workspace=None):
    from .copies import current
    from .store import require_version

    body = current(conn, copy_id, history=False)
    copy, assessment = body["copy"], body["assessment"]
    require_version(copy, payload.version)
    workspace, _ = assessment_scope(conn, assessment["id"], workspace)
    status = reading_status(store, conn, workspace, assessment)
    selected = next((row for row in status["policies"] if row["id"] == payload.policy_id), None)
    if not selected or selected["state"] != "active":
        raise HTTPException(409, "La politique n’est plus applicable. Poursuivez la revue intégrale.")
    record = qualification(conn, workspace, selected["qualification_id"])
    records = all_rows(conn, """SELECT o.region_id,o.evidence_hash,j.payload,j.result
        FROM reading_origin o JOIN job j ON j.id=o.job_id
        WHERE o.copy_id=? AND j.provider=? AND j.model=? AND j.state='awaiting_review'""",
        (copy_id, record["provider"], record["model"]))
    origins = {}
    for row in records:
        result = load(row["result"]) if row["result"] else {}
        entry = load(row["payload"])
        if (result.get("model") == record["reported_model"] and fingerprint(entry.get("identity")) == record["account"]
                and entry["plan"].get("reading_fingerprints") == status["fingerprints"]):
            origins[row["region_id"]] = row["evidence_hash"]
    eligible = [item["id"] for item in copy["regions"] if item["kind"] == record["content"] and without_alert(item)
                and item["id"] in origins and origins[item["id"]] == evidence_hash(item)]
    eligible.sort(key=lambda identifier: fingerprint([payload.policy_id, identifier]))
    count = (len(eligible) * selected["sample_percent"] + 99) // 100
    sample = eligible[:count]
    reviewed = {item["id"] for item in copy["regions"] if item["validated"]} - set(copy.get("reading_acceptances", {}))
    remaining = [identifier for identifier in sample if identifier not in reviewed]
    return body, {"policy_id": payload.policy_id, "version": copy["version"], "eligible": eligible, "sample": sample,
                  "remaining": remaining, "ready": bool(sample) and not remaining,
                  "token": fingerprint([copy_id, payload.version, payload.policy_id, status["fingerprints"], eligible,
                                        sample, remaining])}


def confirm_review(store, conn, copy_id, payload, author, workspace=None):
    from .copies import current, invalidate, persist
    from .grading import dependent, region_criteria

    body, review = review_preview(store, conn, copy_id, payload, workspace)
    if review["token"] != payload.token or not review["ready"]:
        raise HTTPException(409, "Relisez individuellement l’échantillon et actualisez cet aperçu avant de confirmer.")
    copy, assessment = body["copy"], body["assessment"]
    choices = set(review["eligible"]) - set(review["sample"])
    accepted = copy.setdefault("reading_acceptances", {})
    changed = set()
    accepted_now = []
    for item in copy["regions"]:
        if item["id"] in choices and not item["validated"]:
            item["validated"] = True
            accepted[item["id"]] = {"basis": evidence_hash(item), "policy_id": payload.policy_id, "confirmed_by": author,
                                   "confirmed_at": now()}
            accepted_now.append(item["id"])
            changed.update(region_criteria(assessment, item))
    if accepted_now:
        invalidate(copy, dependent(assessment, changed))
        persist(conn, copy, "lecture acceptée après échantillonnage", author=author)
    return current(conn, copy_id)


def accepted_marks(copy):
    recorded = copy.get("reading_acceptances", {})
    return {item["id"]: recorded[item["id"]] for item in copy["regions"]
            if item["validated"] and item["id"] in recorded and recorded[item["id"]]["basis"] == evidence_hash(item)}
