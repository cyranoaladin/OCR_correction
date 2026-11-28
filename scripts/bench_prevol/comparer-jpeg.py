"""Créer des entrées synthétiques et comparer les SHA des JPEG réellement produits par le bac de masquage."""

from hashlib import sha256
from io import BytesIO
import json

from PIL import Image, ImageDraw, PngImagePlugin
from atelier.documents import masked_page

results = {}
for mode, fmt in (
    ("RGB", "JPEG"),
    ("RGB", "PNG"),
    ("RGBA", "PNG"),
    ("L", "JPEG"),
    ("CMYK", "JPEG"),
    ("P", "PNG"),
):
    image = Image.new("RGB", (181, 237), "ivory")
    draw = ImageDraw.Draw(image)
    draw.rectangle((11, 9, 41, 70), fill="red")
    draw.line((20, 14, 158, 216), fill="blue", width=5)
    image = image.convert(mode)
    options = {}
    if mode == "RGBA":
        image.putalpha(118)
    if mode == "P":
        options["transparency"] = 0
    if fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "ANNOTATION_SYNTHETIQUE")
        options["pnginfo"] = info
    else:
        options["comment"] = b"ANNOTATION_SYNTHETIQUE"
    for orientation in (1, 6):
        exif = Image.Exif()
        exif[274] = orientation
        exif[315] = "ANNOTATION_SYNTHETIQUE"
        buf = BytesIO()
        image.save(buf, fmt, exif=exif, **options)
        for crop in (None, [0.1, 0.2, 0.5, 0.4]):
            out = masked_page(buf.getvalue(), [[0.05, 0.04, 0.18, 0.15]], crop=crop)
            assert b"ANNOTATION_SYNTHETIQUE" not in out
            with Image.open(BytesIO(out)) as result:
                assert (
                    result.mode == "RGB"
                    and not result.getexif()
                    and "comment" not in result.info
                )
            results[f"{mode}/{fmt}/{orientation}/{crop}"] = sha256(out).hexdigest()
print(json.dumps(results, indent=2, sort_keys=True))
