"""Représentation JPEG de lecture, calculée sans fichier dérivé."""

from io import BytesIO

from PIL import Image, __version__ as version_pillow


CACHE_PRIVE = "private, no-cache"
TAILLE_VIGNETTE = 1600


def etag_scan(digest, vignette):
    return f"vue-{TAILLE_VIGNETTE}-{version_pillow}-{digest}" if vignette else digest


def vignette_jpeg(contenu):
    with Image.open(BytesIO(contenu), formats=["JPEG"]) as image:
        if max(image.size) <= TAILLE_VIGNETTE:
            return contenu
        image.thumbnail((TAILLE_VIGNETTE, TAILLE_VIGNETTE), Image.Resampling.LANCZOS)
        tampon = BytesIO()
        image.convert("RGB").save(tampon, "JPEG", quality=90)
        return tampon.getvalue()
