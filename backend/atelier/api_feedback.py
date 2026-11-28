"""Review of structured pedagogical drafts stored with their Responses API jobs."""

from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .assistance import still_current
from .copies import current, persist
from .circuit_preparation import assert_circuit_non_actif
from .feedback import draft_warnings
from .grading import Annotation
from .store import audit, load, require_version

router = APIRouter()


class AnnotationChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0, lt=40, strict=True)
    text: str = Field(min_length=1, max_length=1000)


class DraftReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    job_id: int = Field(ge=1)
    action: Literal["accept", "reject"]
    annotations: list[AnnotationChoice] = Field(default_factory=list, max_length=40)
    appreciation: str | None = Field(default=None, min_length=1, max_length=1000)
    summary: str | None = Field(default=None, min_length=1, max_length=1000)
    replace_appreciation: bool = False
    replace_summary: bool = False


def _local_session(request):
    if not request.state.local_session:
        raise HTTPException(403, "Ouvrez la copie dans l’Atelier local pour relire les brouillons.")


def _latest_draft(store, conn, body):
    copy = body["copy"]
    row = conn.execute("""SELECT id, model, payload, result FROM job WHERE target=? AND kind='feedback'
            AND provider='openai' AND state='awaiting_review'
            AND json_extract(result,'$.application.draft_only')=1 ORDER BY id DESC LIMIT 1""",
                       (copy["id"],)).fetchone()
    if row is None:
        return None
    result = load(row["result"])
    plan = load(row["payload"])["plan"]
    # Subsequent human edits to return texts or PDF preparation do not change the evidence basis.
    scope = {key: value for key, value in plan.items() if key != "strict_copy_version"}
    reviewed = conn.execute("""SELECT json_extract(data,'$.state') FROM audit
        WHERE kind='feedback_api_review' AND entity=? AND json_extract(data,'$.job_id')=?
        ORDER BY id DESC LIMIT 1""", (copy["id"], row["id"])).fetchone()
    state = reviewed[0] if reviewed else "pending"
    if not still_current(store, conn, copy["id"], scope, body=body):
        state = "stale"
    return {"job_id": row["id"], "model": result.get("model") or row["model"], "state": state,
            "content": result["result"]}


def _accepted_text(text):
    value = text.strip()
    warnings = draft_warnings(value)
    if warnings or not value:
        raise HTTPException(422, warnings[0] if warnings else "Le texte retenu est vide.")
    return value


def _accept(copy, draft, review, author):
    chosen = review.annotations
    if not chosen and review.appreciation is None and review.summary is None:
        raise HTTPException(422, "Choisissez au moins un texte à retenir.")
    source = draft["content"]
    provenance = {"job_id": review.job_id, "model": draft["model"]}
    indexes = {item.index for item in chosen}
    if len(indexes) != len(chosen) or any(index >= len(source["annotations"]) for index in indexes):
        raise HTTPException(422, "La sélection contient une annotation inconnue ou en double.")
    if len(copy["annotations"]) + len(chosen) > 300:
        raise HTTPException(409, "La copie dépasse la limite d’annotations. Réduisez la sélection.")
    for field, target, replace, origin, review_field in (
        ("appreciation", "feedback", review.replace_appreciation, "feedback_origin", "feedback_needs_review"),
        ("summary", "copy_summary", review.replace_summary, "summary_origin", "summary_needs_review"),
    ):
        if getattr(review, field) is None:
            continue
        text = _accepted_text(getattr(review, field))
        if source[field] is None:
            raise HTTPException(422, "Le brouillon ne contient pas de proposition pour ce texte.")
        if copy.get(target, "").strip() and copy[target] != text and not replace:
            raise HTTPException(409, "Un texte existe déjà. Confirmez son remplacement ou conservez-le.")
        if copy.get(target) != text:
            copy[target] = text
            copy[origin] = {**provenance, "kind": "api" if text == source[field]["text"] else "human"}
        copy[review_field] = False
    existing = {(item["region_id"], item.get("criterion_id"), item["text"]) for item in copy["annotations"]}
    for choice in chosen:
        item = source["annotations"][choice.index]
        text = _accepted_text(choice.text)
        key = (item["region_id"], item["criterion_id"], text)
        if key in existing:
            continue
        existing.add(key)
        annotation = Annotation(id=uuid4().hex, region_id=item["region_id"], criterion_id=item["criterion_id"],
                                text=text).model_dump()
        copy["annotations"].append({**annotation, "author": author, "revision": copy["version"] + 1})
        copy.setdefault("annotation_origins", {})[annotation["id"]] = {
            **provenance, "kind": "api" if text == item["text"] else "human"
        }


@router.get("/copies/{identifier}/feedback/api")
def api_drafts(request: Request, identifier: int):
    _local_session(request)
    store = request.app.state.store
    with store.transaction() as conn:
        body = current(conn, identifier, history=False)
        return {"version": body["copy"]["version"], "draft": _latest_draft(store, conn, body)}


@router.post("/copies/{identifier}/feedback/api")
def review_api_drafts(request: Request, identifier: int, payload: DraftReview):
    _local_session(request)
    store = request.app.state.store
    author = request.app.state.review_actor
    with store.transaction(write=True) as conn:
        body = current(conn, identifier, history=False)
        copy = body["copy"]
        assert_circuit_non_actif(conn, copy["assessment_id"])
        require_version(copy, payload.version)
        draft = _latest_draft(store, conn, body)
        if not draft or draft["job_id"] != payload.job_id or draft["state"] != "pending":
            raise HTTPException(409, "Le brouillon a changé ou a déjà été traité. Relisez la proposition courante.")
        if payload.action == "accept":
            _accept(copy, draft, payload, author)
            if copy.get("annotation_origins"):
                copy["annotation_origins"] = {
                    item["id"]: copy["annotation_origins"][item["id"]] for item in copy["annotations"]
                    if item["id"] in copy["annotation_origins"]
                }
            persist(conn, copy, "brouillons pédagogiques retenus", author=author)
        audit(conn, "feedback_api_review", identifier, {"job_id": payload.job_id,
            "state": "accepted" if payload.action == "accept" else "rejected", "author": author})
        return current(conn, identifier)
