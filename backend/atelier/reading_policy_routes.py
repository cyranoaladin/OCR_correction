"""Teacher-controlled attestations and policies for sampled reading."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from . import reading_policy as policy
from .idempotency import Mutation, MutationKey
from .store import one


def teacher_session(request: Request):
    if not request.state.local_session or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "Ouvrez la revue depuis la session locale de l’Atelier.")


router = APIRouter(prefix="/reading-qualifications", dependencies=[Depends(teacher_session)])


@router.get("")
def qualifications(request: Request, assessment_id: int, workspace: int | None = None):
    store = request.app.state.store
    with store.transaction() as conn:
        workspace, assessment = policy.assessment_scope(conn, assessment_id, workspace)
        status = policy.reading_status(store, conn, workspace, assessment)
    if any(item["state"] == "stale" and not item["expired_at"] for item in status["policies"]):
        with store.transaction(write=True) as conn:
            workspace, assessment = policy.assessment_scope(conn, assessment_id, workspace)
            status = policy.reading_status(store, conn, workspace, assessment)
            policy.checkpoint_expirations(conn, status)
            status = policy.reading_status(store, conn, workspace, assessment)
    return status


@router.post("", status_code=201)
def record_qualification(request: Request, payload: policy.QualificationInput, key: MutationKey = None,
                         workspace: int | None = None):
    store = request.app.state.store
    mutation = Mutation.for_request(key, ["reading_qualification", workspace], payload.model_dump(), "reading_qualification")
    with store.transaction(write=True) as conn:
        workspace, assessment = policy.assessment_scope(conn, payload.assessment_id, workspace)
        identifier = mutation.replay(conn)
        if identifier is None:
            record = policy.create_qualification(store, conn, workspace, assessment, payload, request.app.state.review_actor)
            mutation.record(conn, record["id"])
        else:
            record = policy.qualification(conn, workspace, identifier)
        return policy.qualification_view(record, assessment, policy.fingerprints(assessment),
                                         policy.account_for(store, record["provider"]))


@router.post("/{record_id}/policies", status_code=201)
def activate_policy(request: Request, record_id: int, payload: policy.ActivationInput, key: MutationKey = None,
                    workspace: int | None = None):
    return apply_policy(request, record_id, payload, True, key, workspace)


@router.post("/{record_id}/policies/disable", status_code=201)
def disable_policy(request: Request, record_id: int, payload: policy.ActivationInput, key: MutationKey = None,
                   workspace: int | None = None):
    return apply_policy(request, record_id, payload, False, key, workspace)


def apply_policy(request, record_id, payload, enabled, key, workspace):
    store = request.app.state.store
    mutation = Mutation.for_request(key, ["reading_policy", workspace, record_id, enabled], payload.model_dump(), "reading_policy")
    with store.transaction(write=True) as conn:
        workspace, assessment = policy.assessment_scope(conn, payload.assessment_id, workspace)
        record = policy.qualification(conn, workspace, record_id)
        if record["profile"] != assessment["profile"]:
            raise HTTPException(409, "La qualification appartient à un autre profil.")
        identifier = mutation.replay(conn)
        if identifier is None:
            result = policy.set_policy(store, conn, workspace, assessment, record_id, payload.sample_percent,
                                       enabled, request.app.state.review_actor)
            mutation.record(conn, result["id"])
            return result
        return one(conn, "SELECT * FROM reading_policy WHERE id=? AND qualification_id=?", (identifier, record_id))


@router.post("/copies/{copy_id}/preview")
def preview_review(request: Request, copy_id: int, payload: policy.ReviewInput, workspace: int | None = None):
    store = request.app.state.store
    with store.transaction() as conn:
        return policy.review_preview(store, conn, copy_id, payload, workspace)[1]


@router.post("/copies/{copy_id}/confirm")
def confirm_review(request: Request, copy_id: int, payload: policy.ConfirmReview, key: MutationKey = None,
                   workspace: int | None = None):
    from .copies import current

    store = request.app.state.store
    mutation = Mutation.for_request(key, ["sampled_reading", workspace, copy_id], payload.model_dump(), "copy")
    with store.transaction(write=True) as conn:
        identifier = mutation.replay(conn)
        if identifier is not None:
            return current(conn, identifier)
        result = policy.confirm_review(store, conn, copy_id, payload, request.app.state.review_actor, workspace)
        mutation.record(conn, copy_id)
        return result


@router.post("/copies/{copy_id}/regions/{region_id}/confirm-individually")
def confirm_individually(request: Request, copy_id: int, region_id: str, payload: policy.ConfirmIndividually,
                         key: MutationKey = None, workspace: int | None = None):
    from .copies import current, persist
    from .store import require_version

    store = request.app.state.store
    mutation = Mutation.for_request(key, ["individual_after_sampling", workspace, copy_id, region_id], payload.model_dump(), "copy")
    with store.transaction(write=True) as conn:
        identifier = mutation.replay(conn)
        body = current(conn, copy_id)
        if identifier is not None:
            return body
        copy, assessment = body["copy"], body["assessment"]
        policy.assessment_scope(conn, assessment["id"], workspace)
        require_version(copy, payload.version)
        if region_id not in copy.get("reading_acceptances", {}):
            raise HTTPException(409, "Cette région n’est plus indiquée comme acceptée par échantillonnage.")
        copy["reading_acceptances"].pop(region_id)
        persist(conn, copy, "confirmation individuelle après échantillonnage", invalidate_snapshot=False,
                author=request.app.state.review_actor)
        mutation.record(conn, copy_id)
        return current(conn, copy_id)
