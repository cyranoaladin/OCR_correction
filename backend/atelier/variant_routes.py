from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from .copies import CopyPatch, get_copy, page_record, patch_copy
from .grading import valid_box
from .idempotency import Mutation, MutationKey, replay_job
from .jobs import enqueue
from .store import all_rows, audit, load, one, require_version

router = APIRouter()


class VariantInput(BaseModel):
    rotation: Literal[0, 90, 180, 270] = 0
    contrast: float = Field(default=1, ge=.75, le=1.5)
    deskew: float = Field(default=0, ge=-10, le=10)
    crop: list[float] | None = Field(default=None, min_length=4, max_length=4)

    @field_validator("crop")
    @classmethod
    def valid_crop(cls, box):
        if box is not None and not valid_box(box):
            raise ValueError("Recadrage hors page.")
        return box


@router.post("/pages/{identifier}/variants", status_code=202)
def prepare_variant_page(request: Request, identifier: int, payload: VariantInput, key: MutationKey = None):
    parameters = payload.model_dump()
    mutation = Mutation.for_request(key, ["image-variant", identifier], parameters, "job")
    with request.app.state.store.transaction(write=True) as conn:
        previous = replay_job(conn, mutation)
        if previous is not None:
            return previous
        page = page_record(conn, identifier)
        job = enqueue(conn, "image_variant", identifier, {"digest": page["digest"], "parameters": parameters})
        mutation.record(conn, job["id"])
        return job


@router.get("/pages/{identifier}/variants")
def variants(request: Request, identifier: int):
    with request.app.state.store.transaction() as conn:
        page_record(conn, identifier)
        rows = all_rows(conn, "SELECT * FROM image_transform WHERE page_id=? ORDER BY id DESC", (identifier,))
    return [{**row, "parameters": load(row["parameters"]), "geometry": load(row["geometry"])} for row in rows]


@router.get("/pages/{identifier}/variants/{variant}/image")
def variant_image(request: Request, identifier: int, variant: int):
    store = request.app.state.store
    with store.transaction() as conn:
        row = one(conn, "SELECT digest FROM image_transform WHERE page_id=? AND id=?", (identifier, variant))
    return FileResponse(store.blobs / row["digest"], media_type="image/jpeg")


class VariantSelection(BaseModel):
    version: int = Field(ge=1)
    variant_id: int = Field(ge=1)
    box: list[float] = Field(min_length=4, max_length=4)

    @field_validator("box")
    @classmethod
    def validate_box(cls, box):
        if not valid_box(box):
            raise ValueError("Sélection hors aperçu.")
        return box


def canonical_selection(geometry, box):
    x, y, w, h = box
    rows = geometry["inverse_transform"]
    a, b, c = rows[0]
    d, e, f = rows[1]
    corners = [(a * u + b * v + c, d * u + e * v + f) for u, v in
               ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
    left, top, width, height = geometry["source_crop"]
    xmin = max(left, min(point[0] for point in corners))
    ymin = max(top, min(point[1] for point in corners))
    xmax = min(left + width, max(point[0] for point in corners))
    ymax = min(top + height, max(point[1] for point in corners))
    result = [xmin, ymin, xmax - xmin, ymax - ymin]
    if not valid_box(result):
        raise HTTPException(422, "Sélectionnez une zone qui recouvre le scan.")
    return result


def variant_projection(conn, identifier, region_id, payload):
    copy = get_copy(conn, identifier)
    require_version(copy, payload.version)
    region = next((item for item in copy["regions"] if item["id"] == region_id), None)
    if region is None:
        raise HTTPException(404, "Région introuvable dans cette copie.")
    variant = one(conn, "SELECT geometry FROM image_transform WHERE id=? AND page_id=?",
                  (payload.variant_id, region["page_id"]), "Aperçu incompatible avec la page de la région.")
    return {**region, "box": canonical_selection(load(variant["geometry"]), payload.box),
            "validated": False, "variant_id": payload.variant_id}


@router.post("/copies/{identifier}/regions/{region_id}/variant-selection/projection")
def project_variant_selection(request: Request, identifier: int, region_id: str, payload: VariantSelection):
    with request.app.state.store.transaction() as conn:
        return variant_projection(conn, identifier, region_id, payload)


@router.post("/copies/{identifier}/regions/{region_id}/variant-selection")
def select_from_variant(request: Request, identifier: int, region_id: str, payload: VariantSelection):
    with request.app.state.store.transaction(write=True) as conn:
        projected = variant_projection(conn, identifier, region_id, payload)
        copy = get_copy(conn, identifier)
        regions = [projected if item["id"] == region_id else item for item in copy["regions"]]
        result = patch_copy(conn, identifier, CopyPatch(version=payload.version, regions=regions),
                            author=request.app.state.review_actor)
        audit(conn, "région délimitée sur aperçu", identifier,
              {"region": region_id, "variant_id": payload.variant_id, "preview_box": payload.box,
               "canonical_box": projected["box"]})
        return result
