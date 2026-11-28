import csv
import hashlib
import io
import re
import shutil
import stat
import subprocess
import zipfile

import pytest
from PIL import Image, ImageDraw
from reportlab.pdfgen import canvas

from atelier.documents import DocumentError, masked_page, prepare_upload, transformed_box
from atelier.exports import snapshot_csv, snapshot_pdf


def drawing(color="navy", width=400, height=560):
    image = Image.new("RGB", (width, height), "white")
    ImageDraw.Draw(image).rectangle((10, 20, 110, 65), fill=color)
    return image


def image_bytes(color="navy", format="PNG"):
    buffer = io.BytesIO()
    drawing(color).save(buffer, format=format)
    return buffer.getvalue()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def archive(*files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zipped:
        for name, content in files:
            zipped.writestr(name, content)
    return buffer.getvalue()


def scan_pdf():
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(300, 400))
    for page in range(4):
        pdf.setPageRotation(180 if page == 1 else 0)
        if page < 3:
            pdf.drawString(30 + page, 350, f"Page {page + 1} - Copie fictive")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_prepare_multipage_keeps_original_and_tracks_origin(tmp_path):
    raw = scan_pdf()
    [result] = prepare_upload("copies.pdf", raw, tmp_path)
    assert result["digest"] == digest(raw)
    assert (tmp_path / result["digest"]).read_bytes() == raw
    pages = result["pages"]
    assert [p["index"] for p in pages] == [1, 2, 3, 4]
    assert [p["source_rotation"] for p in pages] == [0, 180, 0, 0]
    assert [p["blank"] for p in pages] == [False, False, False, True]
    assert pages[1]["rotation"] == 0
    assert len({p["digest"] for p in pages}) == 4
    assert (tmp_path / pages[1]["thumbnail"]).is_file()


def test_reference_pdf_produces_a_reviewable_text_draft(tmp_path):
    raw = scan_pdf()
    [reference] = prepare_upload("sujet.pdf", raw, tmp_path, extract_text=True)
    assert reference["text_draft"].splitlines()[0] == "Page 1 - Copie fictive"
    assert "Page 3 - Copie fictive" in reference["text_draft"]
    assert len(reference["pages"]) == 4
    assert "text_draft" not in prepare_upload("copies.pdf", raw, tmp_path)[0]


def test_reference_txt_preserves_accents_and_original_and_bounds_draft(tmp_path):
    label = "Évaluation d’été — Exercice 1\r\nÀ justifier."
    raw = ("\ufeff" + label + "\r\n" + "é" * 100_001).encode("utf-8")
    [reference] = prepare_upload("corrigé.txt", raw, tmp_path, extract_text=True)
    assert reference["pages"] == []
    assert len(reference["text_draft"]) == 100_000
    assert reference["text_draft"].startswith(label.replace("\r\n", "\n"))
    assert (tmp_path / reference["digest"]).read_bytes() == raw


def test_reference_images_have_no_text_and_invalid_txt_is_refused(tmp_path):
    [reference] = prepare_upload("sujet.png", image_bytes(), tmp_path, extract_text=True)
    assert reference["text_draft"] == ""
    with pytest.raises(DocumentError, match="UTF-8"):
        prepare_upload("sujet.txt", b"\xff\xfe\0", tmp_path, extract_text=True)


def test_scan_txt_is_refused_without_reference_mode(tmp_path):
    with pytest.raises(DocumentError, match="format non pris en charge"):
        prepare_upload("copie.txt", "À justifier.".encode("utf-8"), tmp_path)


def test_reimport_uses_same_blobs_and_detects_a_page_shared_by_two_uploads(tmp_path):
    png = image_bytes()
    [first] = prepare_upload("copie.png", png, tmp_path)
    before = list(tmp_path.iterdir())
    assert prepare_upload("copie.png", png, tmp_path) == [first]
    assert list(tmp_path.iterdir()) == before
    container = io.BytesIO()
    drawing().save(container, "PNG", optimize=True)
    [second] = prepare_upload("copie bis.png", container.getvalue(), tmp_path)
    assert first["digest"] != second["digest"]
    assert first["pages"][0]["digest"] == second["pages"][0]["digest"]


@pytest.mark.parametrize("name", ["../copie.png", "copies/../../copie.png", "/copie.png", "C:\\copie.png", "copies\\copie.png"])
def test_zip_rejects_unsafe_paths_before_writing_anything(tmp_path, name):
    raw = archive(("copie-valide.png", image_bytes()), (name, image_bytes()))
    with pytest.raises(DocumentError, match="Chemin"):
        prepare_upload("copies.zip", raw, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name,payload", [
    ("lien.png", b"target.png"),
    ("archive.zip", b"PK\x03\x04"),
    ("expansion.png", b"x" * (2 * 1024 * 1024)),
])
def test_zip_rejects_symlinks_nested_archives_and_high_expansion(tmp_path, name, payload):
    if name == "lien.png":
        link = zipfile.ZipInfo(name)
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        name = link
    with pytest.raises(DocumentError):
        prepare_upload("copies.zip", archive((name, payload)), tmp_path)
    assert not list(tmp_path.iterdir())


def test_zip_keeps_valid_entry_if_another_file_has_wrong_signature(tmp_path):
    raw = archive(("copie.png", image_bytes()), ("trompeur.pdf", image_bytes()))
    correct, error = prepare_upload("copies.zip", raw, tmp_path)
    assert correct["name"] == "copie.png"
    assert correct["container_digest"] == digest(raw)
    assert (tmp_path / correct["container_digest"]).read_bytes() == raw
    assert error["name"] == "trompeur.pdf"
    assert "error" in error
    with pytest.raises(DocumentError):
        prepare_upload("trompeur.pdf", image_bytes(), tmp_path)


def test_masked_preview_is_flattened_opaque_and_metadata_free():
    original = io.BytesIO()
    image = drawing()
    metadata = Image.Exif()
    metadata[270] = "Identité fictive Étincelle"
    image.save(original, format="JPEG", exif=metadata)
    raw = original.getvalue()
    result = masked_page(raw, [[0.01, 0.02, 0.38, 0.14]])
    with Image.open(io.BytesIO(result)) as masked:
        assert masked.format == "JPEG"
        assert not masked.getexif()
        assert set(masked.info) <= {"jfif", "jfif_version", "jfif_unit", "jfif_density"}
        assert masked.getpixel((50, 40)) == (0, 0, 0)
        assert masked.getpixel((350, 500)) == (255, 255, 255)
    assert b"Exif" not in result
    assert b"fictional.jpg" not in result
    with pytest.raises(DocumentError):
        masked_page(raw, [[0.9, 0.9, 0.2, 0.2]])


def test_region_transform_uses_crop_rotation_and_preserves_partial_intersection():
    full = transformed_box([0.05, 0.25, 0.35, 0.5], 90, [0.1, 0.1, 0.8, 0.8])
    assert full == pytest.approx([0.1875, 0, 0.625, 0.375])
    assert transformed_box([0, 0, 0.02, 0.02], 90, [0.1, 0.1, 0.8, 0.8]) is None


def snapshot_fixture(tmp_path):
    [record] = prepare_upload("copie.png", image_bytes(), tmp_path)
    [attachment] = record["pages"]
    return {
        "id": "valid-001",
        "created_at": "2026-11-21T10:00:00Z",
        "assessment": {
            "title": "Devoir fictif — Raisonnement et code",
            "date": "2026-11-20",
            "profile": "Mathématiques",
            "rubric": [{"id": "C1", "question": "Q1", "label": "Justification", "max": "5,00"}],
        },
        "student": {"student_id": "001", "nom": "D’Astérion-Fictif", "prenom": "Érèse"},
        "copy": {
            "id": "copy-001",
            "pages": [
                dict(attachment, id="page-1", rotation=90),
                dict(attachment, id="page-2", rotation=0, crop=[0.01, 0.01, 0.98, 0.98]),
            ],
            "regions": [
                {"id": "r1", "page_id": "page-1", "box": [0.02, 0.03, 0.3, 0.1], "text": "x² ≠ 0 ⇒ x ≠ 0"},
                {"id": "r2", "page_id": "page-2", "box": [0.02, 0.03, 0.3, 0.1], "text": "if x:\n    return x * 2", "kind": "code"},
            ],
            "decisions": {"C1": {"points": "3.75"}},
            "annotations": [
                {"id": "a1", "region_id": "r1", "text": "Repère formule x² ≠ 0 ⇒ x ≠ 0. " + "À reprendre avec les hypothèses du sujet. " * 110, "visible": True},
                {"id": "a2", "region_id": "r2", "text": "if x:\n    return x * 2", "visible": True},
                {"id": "a3", "region_id": "r1", "text": "Diagnostic enseignant privé", "visible": False},
            ],
            "feedback": "Justifiez le domaine et étayez les résultats intermédiaires.",
        },
        "score": {"total": "3.75", "maximum": "5", "grade": "15.00"},
    }


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="Poppler indisponible")
def test_pdf_modes_readable_long_unicode_code_and_hidden_annotations(tmp_path):
    snapshot = snapshot_fixture(tmp_path)
    for mode in ("annotated", "dossier"):
        data = snapshot_pdf(snapshot, tmp_path, mode)
        file = tmp_path / f"{mode}.pdf"
        file.write_bytes(data)
        extracted = subprocess.run(["pdftotext", "-layout", str(file), "-"], check=True, capture_output=True, text=True).stdout
        assert "Diagnostic enseignant privé" not in extracted
        assert "15,00" in extracted
        assert "Érèse" in extracted
        assert "x² ≠ 0 ⇒ x ≠ 0" in extracted
        assert "    return x * 2" in extracted
        assert re.sub(r"\s+", " ", extracted).count("À reprendre avec les hypothèses") >= 109
        assert len(extracted.split("\f")) >= 5
    assert snapshot_pdf(snapshot, tmp_path, "annotated") != snapshot_pdf(snapshot, tmp_path, "dossier")


def test_csv_exact_grade_keeps_identifiers_and_neutralizes_only_text(tmp_path):
    snapshot = snapshot_fixture(tmp_path)
    snapshot["student"]["nom"] = " \t=Somme(A1)"
    snapshot["student"]["prenom"] = "Érèse"
    for separator, decimal in [(";", ","), (",", "."), ("\t", ",")]:
        payload = snapshot_csv([snapshot], separator, decimal)
        [row] = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig")), delimiter=separator))
        assert row["student_id"] == "001"
        assert row["nom"].startswith("'")
        assert row["prenom"] == "Érèse"
        assert row["points"] == f"3{decimal}75"
        assert row["note_sur_20"] == f"15{decimal}00"
        assert row["instantane"] == "valid-001"


def test_rgb_mask_pipeline_preserves_pixels_and_strips_metadata_without_rgb_conversions(monkeypatch):
    from atelier import documents

    image = Image.new("RGB", (48, 64), "#3866a0")
    exif = Image.Exif()
    exif[274] = 6
    exif[315] = "Autrice fictive"
    original = io.BytesIO()
    image.save(original, "JPEG", quality=85, exif=exif, comment=b"synthetic only")
    converted = []
    convert = Image.Image.convert
    def observed(self, mode=None, *args, **kwargs):
        if self.mode == mode == "RGB":
            converted.append(self.size)
        return convert(self, mode, *args, **kwargs)
    monkeypatch.setattr(Image.Image, "convert", observed)
    decoded, rotation = documents._image(original.getvalue(), documents.limits())
    saved = documents._jpeg(decoded)
    with Image.open(io.BytesIO(saved)) as sealed:
        assert sealed.size == (64, 48) and rotation == 90
        assert sealed.getexif().get(315) is None and "comment" not in sealed.info
        assert sealed.getpixel((12, 12)) == decoded.getpixel((12, 12))
    assert converted == []
