"""Variantes locales d'une page et correspondance affine avec le scan canonique."""

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

from atelier.documents import (
    DocumentError,
    _bound_pixels,
    _canonical_box,
    _image,
    _isolated,
    _jpeg,
    _pixel_box,
    _read_staged,
    limits,
)


def prepare_variant(
    raw: bytes, *, rotation: int = 0, contrast: float = 1.0,
    crop: list[float] | None = None, deskew: float = 0.0,
) -> dict:
    """Rend une variante JPEG et ses matrices normalisées, sans modifier le JPEG source."""
    config = limits()
    if len(raw) > config["upload_bytes"] or not raw.startswith(b"\xff\xd8\xff"):
        raise DocumentError("La variante doit partir d’une page JPEG canonique sous la limite de taille.")
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise DocumentError("La rotation doit être 0°, 90°, 180° ou 270°.")
    if not isinstance(deskew, (int, float)) or isinstance(deskew, bool) or not -10 <= deskew <= 10:
        raise DocumentError("Le redressement doit rester entre −10° et 10°.")
    if not isinstance(contrast, (int, float)) or isinstance(contrast, bool) or not 0.75 <= contrast <= 1.5:
        raise DocumentError("Le contraste doit rester entre 0,75 et 1,5.")
    if crop is not None:
        crop = _canonical_box(crop)
    with tempfile.TemporaryDirectory(prefix="atelier-variante-") as directory:
        staging = Path(directory)
        report = _isolated(
            staging, "variant", raw, config, entry_script=Path(__file__),
            rotation=rotation, contrast=contrast, crop=crop, deskew=deskew,
        )
        return {**report, "jpeg": _read_staged(staging / "output" / "variant.jpg", config["upload_bytes"])}


def _rotation_angles(rotation: int, deskew: float) -> tuple[float, float]:
    offset = math.radians(deskew)
    c, s = math.cos(offset), math.sin(offset)
    return {
        0: (c, s),
        90: (-s, c),
        180: (-c, -s),
        270: (s, -c),
    }[rotation]


def _render(raw: bytes, config: dict, rotation: int, contrast: float, crop, deskew: float):
    from PIL import Image, ImageEnhance

    image, _ = _image(raw, config)
    width, height = image.size
    left, top, right, bottom = (0, 0, width, height) if crop is None else _pixel_box(crop, width, height)
    local_width, local_height = right - left, bottom - top
    _bound_pixels(local_width, local_height, config)
    c, s = _rotation_angles(rotation, deskew)
    target_width = math.ceil(abs(c) * local_width + abs(s) * local_height)
    target_height = math.ceil(abs(s) * local_width + abs(c) * local_height)
    _bound_pixels(target_width, target_height, config)
    out_x, out_y = target_width / 2, target_height / 2
    src_x, src_y = (left + right) / 2, (top + bottom) / 2

    # Deux repères normalisés avec l'origine en haut à gauche.
    transform = [
        [c * width / target_width, -s * height / target_width, (out_x - c * src_x + s * src_y) / target_width],
        [s * width / target_height, c * height / target_height, (out_y - s * src_x - c * src_y) / target_height],
        [0, 0, 1],
    ]
    inverse = [
        [c * target_width / width, s * target_height / width, (src_x - c * out_x - s * out_y) / width],
        [-s * target_width / height, c * target_height / height, (src_y + s * out_x - c * out_y) / height],
        [0, 0, 1],
    ]

    # Rendu dans le cadre recadré. Les zones extérieures restent blanches.
    if crop is not None:
        image = image.crop((left, top, right, bottom))
    if contrast != 1:
        image = ImageEnhance.Contrast(image).enhance(contrast)
    if rotation or deskew:
        image = image.transform(
            (target_width, target_height), Image.Transform.AFFINE,
            (c, s, local_width / 2 - c * out_x - s * out_y,
             -s, c, local_height / 2 + s * out_x - c * out_y),
            resample=Image.Resampling.BICUBIC if deskew else Image.Resampling.NEAREST,
            fillcolor="white",
        )
    return _jpeg(image), {
        "width": target_width,
        "height": target_height,
        "transform": transform,
        "inverse_transform": inverse,
        "source_crop": [left / width, top / height, local_width / width, local_height / height],
    }


def _child():
    output = Path("/output")
    parameters = json.loads(Path("/input/parameters.json").read_text(encoding="utf-8"))
    try:
        data, report = _render(Path("/input/source").read_bytes(), **parameters)
        (output / "variant.jpg").write_bytes(data)
    except DocumentError as error:
        report = {"error": str(error)}
    (output / "result.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    _child()
