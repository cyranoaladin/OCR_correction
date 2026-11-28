"""Exports imprimables tirés d’un instantané, sans recalcul de la note."""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from atelier.documents import DocumentError, transformed_box


PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 36
NAVY = colors.HexColor("#172b43")
MUTED = colors.HexColor("#48576b")
ACCENT = colors.HexColor("#2e617e")
ANCHOR_GUTTER = 68


@lru_cache(maxsize=1)
def _fonts():
    names = {
        "AtelierSans": "DejaVuSans.ttf",
        "AtelierBold": "DejaVuSans-Bold.ttf",
        "AtelierCode": "DejaVuSansMono.ttf",
    }
    folder = Path("/usr/share/fonts/truetype/dejavu")
    for name, filename in names.items():
        if not (folder / filename).is_file():
            raise DocumentError("Polices DejaVu absentes. Installez le paquet fonts-dejavu-core pour exporter en PDF.")
        pdfmetrics.registerFont(TTFont(name, str(folder / filename)))


def _plain(value) -> str:
    if value is None:
        return ""
    return "".join(char for char in str(value) if ord(char) >= 32 or char in "\n\t").replace("\t", "    ")


def _one_line(value) -> str:
    return " ".join(_plain(value).split())


def _number(value, decimal: str = ",") -> str:
    if value is None:
        return ""
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation as error:
        raise DocumentError("Valeur numérique invalide dans cet instantané.") from error
    if not number.is_finite():
        raise DocumentError("Valeur numérique invalide dans cet instantané.")
    return format(number, "f").replace(".", decimal)


def _text_cell(value) -> str:
    if value is None:
        return ""
    text = str(value)
    leading = text.lstrip("\ufeff \t\r\n\v\f")
    if text.startswith(("\t", "\r", "\n")) or leading[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _status(snapshot: dict) -> str:
    raw_state = snapshot.get("status", snapshot.get("state", "validated"))
    if snapshot.get("provisional") or raw_state in {"provisional", "draft", "provisoire"}:
        return "Provisoire"
    if snapshot.get("stale") or raw_state in {"stale", "superseded", "archived", "ancienne"}:
        return "Ancienne version"
    return "Validée"


def _feedback(snapshot: dict) -> str:
    feedback = snapshot["copy"].get("feedback", "")
    if isinstance(feedback, dict):
        return _plain(feedback.get("text", ""))
    return _plain(feedback)


def snapshot_csv(snapshots: list[dict], separator: str = ";", decimal: str = ",") -> bytes:
    """CSV UTF-8 avec BOM, séparateur et décimales choisis par l’enseignant."""
    if separator not in (";", ",", "\t") or decimal not in (",", "."):
        raise DocumentError("Séparateur CSV ou séparateur décimal non pris en charge.")
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=separator)
    includes_summary = any(item["copy"].get("copy_summary") for item in snapshots)
    includes_references = any(item["assessment"].get("structured_rubric") for item in snapshots)
    writer.writerow((
        "student_id", "nom", "prenom", "evaluation", "matiere", "date",
        "points", "maximum", "note_sur_20", "statut", "instantane", "appreciation",
    ) + (("bilan_de_copie",) if includes_summary else ())
      + (("version_references", "bareme_json_sha256") if includes_references else ()))
    for snapshot in snapshots:
        assessment = snapshot["assessment"]
        student = snapshot["student"]
        score = snapshot["score"]
        writer.writerow((
            _text_cell(student.get("student_id")), _text_cell(student.get("nom")), _text_cell(student.get("prenom")),
            _text_cell(assessment.get("title")), _text_cell(assessment.get("profile")), _text_cell(assessment.get("date")),
            _number(score.get("total"), decimal), _number(score.get("maximum"), decimal),
            _number(score.get("grade"), decimal), _status(snapshot), _text_cell(snapshot["id"]),
            _text_cell(_feedback(snapshot)),
        ) + ((_text_cell(snapshot["copy"].get("copy_summary")),) if includes_summary else ())
          + ((assessment.get("version"), assessment.get("structured_rubric", {}).get("digest", ""))
             if includes_references else ()))
    return output.getvalue().encode("utf-8-sig")


def _fit(text: str, font: str, size: int, width: float):
    if pdfmetrics.stringWidth(text, font, size) <= width:
        return text
    while text and pdfmetrics.stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text + "…"


def _wrapped(text: str, font: str, size: int, width: float):
    """Vérifie la largeur réelle des glyphes et garde les retraits de code."""
    for paragraph in _plain(text).split("\n"):
        if not paragraph:
            yield ""
            continue
        line = ""
        for token in re.findall(r"\s+|\S+", paragraph):
            candidate = line + token
            if pdfmetrics.stringWidth(candidate, font, size) <= width:
                line = candidate
                continue
            if line.strip():
                yield line.rstrip()
                line = ""
            if not token.strip():
                continue
            for char in token:
                if line and pdfmetrics.stringWidth(line + char, font, size) > width:
                    yield line
                    line = ""
                line += char
        if line:
            yield line.rstrip()


def _student_name(snapshot: dict) -> str:
    return _one_line(f"{snapshot['student'].get('prenom', '')} {snapshot['student'].get('nom', '')}")


def _header(pdf, snapshot: dict, section: str):
    width = PAGE_WIDTH - 2 * MARGIN
    pdf.setFillColor(NAVY)
    pdf.rect(MARGIN, PAGE_HEIGHT - 38, 19, 3, fill=1, stroke=0)
    pdf.setFont("AtelierBold", 9)
    pdf.drawString(MARGIN + 27, PAGE_HEIGHT - 38, "ATELIER DE CORRECTION")
    pdf.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 38, _status(snapshot).upper())
    pdf.setFont("AtelierBold", 16)
    pdf.drawString(MARGIN, PAGE_HEIGHT - 64, _fit(section, "AtelierBold", 16, width))
    pdf.setFont("AtelierSans", 9)
    pdf.setFillColor(MUTED)
    assessment = snapshot["assessment"]
    context = f"{_student_name(snapshot)}   ·   {_one_line(assessment.get('profile'))}   ·   {_one_line(assessment.get('date'))}"
    pdf.drawString(MARGIN, PAGE_HEIGHT - 81, _fit(context, "AtelierSans", 9, width))
    pdf.setStrokeColor(colors.HexColor("#bbcad6"))
    pdf.line(MARGIN, PAGE_HEIGHT - 90, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 90)


def _footer(pdf, snapshot: dict):
    pdf.setFillColor(MUTED)
    pdf.setFont("AtelierSans", 8)
    reference = f"Instantané {_one_line(snapshot['id'])}   ·   {_one_line(snapshot.get('created_at'))}"
    pdf.drawString(MARGIN, 24, _fit(reference, "AtelierSans", 8, PAGE_WIDTH - 120))
    pdf.drawRightString(PAGE_WIDTH - MARGIN, 24, str(pdf.getPageNumber()))
    pdf.showPage()


def _page_image(page: dict, root: Path):
    digest = page["digest"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise DocumentError("Empreinte d’une page invalide dans l’instantané.")
    try:
        with Image.open(root / digest, formats=["JPEG"]) as source:
            image = source.copy()
    except (OSError, ValueError) as error:
        raise DocumentError("Une page de cet instantané est absente ou illisible.") from error
    rotation = page.get("rotation", 0)
    transpose = {
        0: None,
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    if rotation not in transpose:
        raise DocumentError("Rotation de page invalide.")
    return image if rotation == 0 else image.transpose(transpose[rotation])


def _draw_locator(pdf, box, center_x, center_y, landscape):
    """Dessine une carte de la page imprimée, avec le rectangle en coordonnées relatives."""
    width, height = (26, 19) if landscape else (19, 26)
    left, bottom = center_x - width / 2, center_y - height / 2
    x, y, w, h = box
    pdf.setLineWidth(0.5)
    pdf.setStrokeColor(colors.HexColor("#9ca9b7"))
    pdf.rect(left, bottom, width, height)
    pdf.setStrokeColor(ACCENT)
    pdf.setFillColor(colors.HexColor("#c3e0ef"))
    pdf.rect(left + x * width, bottom + (1 - y - h) * height, w * width, h * height, fill=1, stroke=1)


def _draw_anchors(pdf, anchors, edge, bottom, width, height):
    """Les traits et numéros de repère restent dans la marge, à droite du scan."""
    top = bottom + height
    spacing, minimum_y = 34, 66
    previous = top + spacing - 15
    capacity = max(0, 1 + int((top - 15 - minimum_y) // spacing))
    positions = []
    for number, box, _, margin_position in anchors:
        source_y = top - height * (box[1] + box[3] / 2)
        desired_y = top - height * margin_position if margin_position is not None else source_y
        positions.append((desired_y, number, source_y, box))
    positions.sort(reverse=True)
    visible = positions[:capacity]
    for index, (position, number, source_y, box) in enumerate(visible):
        floor = minimum_y + (len(visible) - index - 1) * spacing
        marker_y = max(floor, min(position, previous - spacing))
        pdf.setLineWidth(0.6)
        pdf.setStrokeColor(ACCENT)
        pdf.line(edge + 4, source_y, edge + 14, marker_y)
        _draw_locator(pdf, box, edge + 29, marker_y, width > height)
        pdf.setFillColor(ACCENT)
        pdf.setFont("AtelierBold", 9)
        pdf.drawString(edge + 47, marker_y - 3, str(number))
        previous = marker_y
    if hidden := len(positions) - len(visible):
        pdf.setFillColor(MUTED)
        pdf.setFont("AtelierSans", 8)
        pdf.drawString(edge + 5, 43, f"+ {hidden} sur la fiche")


def _scan_page(pdf, snapshot: dict, root: Path, page: dict, index: int, anchors, annotated: bool):
    _header(pdf, snapshot, f"Scan {index} / {len(snapshot['copy']['pages'])}")
    image = _page_image(page, root)
    available_width = PAGE_WIDTH - 2 * MARGIN - (ANCHOR_GUTTER if anchors else 0)
    available_height = PAGE_HEIGHT - 151
    factor = min(available_width / image.width, available_height / image.height)
    width, height = image.width * factor, image.height * factor
    left = MARGIN + (available_width - width) / 2
    bottom = PAGE_HEIGHT - 105 - height
    pdf.drawImage(ImageReader(image), left, bottom, width, height)
    pdf.setStrokeColor(colors.HexColor("#bdc9d1"))
    pdf.setLineWidth(0.5)
    pdf.rect(left, bottom, width, height, stroke=1, fill=0)
    if annotated and anchors:
        pdf.saveState()
        pdf.setFillColor(colors.HexColor("#f6c344"))
        pdf.setFillAlpha(.15)
        for _, (x, y, w, h), highlight, _ in anchors:
            if highlight:
                pdf.rect(left + x * width, bottom + (1 - y - h) * height, w * width, h * height, fill=1, stroke=0)
        pdf.restoreState()
        _draw_anchors(pdf, anchors, left + width, bottom, width, height)
    _footer(pdf, snapshot)


class _Sheet:
    def __init__(self, pdf, snapshot):
        self.pdf = pdf
        self.snapshot = snapshot
        self.title = "Fiche de correction"
        self.new_page()

    def new_page(self):
        _header(self.pdf, self.snapshot, self.title)
        self.y = PAGE_HEIGHT - 112

    def block(self, value, font="AtelierSans", size=10, spacing=14):
        for line in _wrapped(value, font, size, PAGE_WIDTH - 2 * MARGIN):
            if self.y < 55:
                _footer(self.pdf, self.snapshot)
                self.new_page()
            self.pdf.setFillColor(NAVY)
            self.pdf.setFont(font, size)
            self.pdf.drawString(MARGIN, self.y, line)
            self.y -= spacing
        self.y -= 4

    def section(self, title):
        if self.y < 98:
            _footer(self.pdf, self.snapshot)
            self.new_page()
        self.y -= 5
        self.block(title, "AtelierBold", 11, 16)

    def marker(self, number, page_number, box, landscape):
        if self.y < 94:
            _footer(self.pdf, self.snapshot)
            self.new_page()
        label = f"page {page_number}" if page_number is not None else "ancrage général"
        self.pdf.setFillColor(NAVY)
        self.pdf.setFont("AtelierBold", 9)
        if box:
            _draw_locator(self.pdf, box, MARGIN + 13, self.y - 1, landscape)
            self.pdf.setFillColor(NAVY)
        self.pdf.drawString(MARGIN + (35 if box else 0), self.y - 4, f"Repère {number}  ·  {label}")
        self.y -= 25 if box else 18


def _rubric_list(assessment: dict) -> list[dict]:
    rubric = assessment.get("rubric", [])
    return rubric.get("criteria", []) if isinstance(rubric, dict) else rubric


def _draw_sheet(pdf, snapshot: dict, comments: list[tuple]):
    sheet = _Sheet(pdf, snapshot)
    assessment = snapshot["assessment"]
    score = snapshot["score"]
    sheet.block(assessment.get("title", ""), "AtelierBold", 14, 20)
    grade = _number(score.get("grade"))
    if grade:
        sheet.block(f"{grade} / 20   ·   {_number(score.get('total'))} / {_number(score.get('maximum'))} points", "AtelierBold", 14, 20)
    else:
        sheet.block("Note en attente", "AtelierBold", 14, 20)
    school_id = _one_line(snapshot["student"].get("student_id"))
    if school_id:
        sheet.block(f"Identifiant élève  {school_id}")
    if structured := assessment.get("structured_rubric"):
        sheet.block(f"Références v{assessment['version']} · Barème JSON SHA-256 {structured['digest'][:12]}")

    criteria = _rubric_list(assessment)
    if criteria:
        sheet.section("Détail du barème")
        for criterion in criteria:
            decision = snapshot["copy"].get("decisions", {}).get(criterion["id"]) or {}
            points = _number(decision.get("points"))
            maximum = _number(criterion.get("max"))
            value = f"{points} / {maximum}" if points else "Neutralisé" if decision.get("status") == "neutralise" else "En attente"
            sheet.block(f"{_one_line(criterion.get('question'))}   {_one_line(criterion.get('label') or criterion['id'])}   ·   {value}")
            proof = snapshot["copy"].get("oral_evidence", {}).get(criterion["id"])
            if proof and proof["version"] == decision.get("oral_evidence_version") and decision.get("status") == "evalue":
                sheet.block(f"Réponse orale observée le {proof['observed_on']} · constat v{proof['version']}")
                sheet.block(proof["response"])

    appraisal = _feedback(snapshot)
    if appraisal:
        sheet.section("Appréciation")
        sheet.block(appraisal)

    if summary := snapshot["copy"].get("copy_summary"):
        sheet.section("Bilan de copie")
        sheet.block(summary)

    if comments:
        sheet.section("Commentaires sur la copie")
        for number, page_number, box, landscape, code, comment, criterion_id in comments:
            sheet.marker(number, page_number, box, landscape)
            if criterion_id:
                sheet.block(f"Critère {criterion_id}")
            sheet.block(comment, "AtelierCode" if code else "AtelierSans")
    _footer(pdf, snapshot)


def write_snapshot_pdf(target, snapshot: dict, root: Path, mode: str = "annotated", *, check_pending=None, report=None):
    """Imprime les scans intégraux et la fiche dans le flux demandé."""
    if mode not in ("annotated", "dossier"):
        raise DocumentError("Mode PDF inconnu.")
    _fonts()
    pdf = canvas.Canvas(target, pagesize=A4, pageCompression=1, invariant=True)
    pdf.setTitle(_one_line(snapshot["assessment"].get("title")) or "Atelier de correction")
    pdf.setAuthor("Atelier de correction")
    copy = snapshot["copy"]
    pages = copy["pages"]
    positions = {page["id"]: (index, page) for index, page in enumerate(pages, 1)}
    regions = {region["id"]: region for region in copy.get("regions", [])}
    comments = []
    anchors_by_page = {}
    annotations = copy.get("annotations", [])
    for annotation in annotations:
        if annotation.get("visible", True) and annotation.get("text"):
            region = regions.get(annotation.get("region_id"), {})
            number = len(comments) + 1
            position, page = positions.get(region.get("page_id"), (None, None))
            box = landscape = None
            if page and region.get("box"):
                rotation = page.get("rotation", 0)
                box = transformed_box(region["box"], rotation)
                landscape = (page.get("width", 0) > page.get("height", 0)) ^ (rotation in (90, 270))
                anchors_by_page.setdefault(page["id"], []).append((number, box, annotation.get("highlight", False),
                                                                  annotation.get("margin_position")))
            code = region.get("kind") == "code" or region.get("type") == "code"
            comments.append((number, position, box, landscape, code, annotation["text"], annotation.get("criterion_id")))
    for index, page in enumerate(pages, 1):
        if check_pending is not None:
            check_pending()
        _scan_page(pdf, snapshot, root, page, index, anchors_by_page.get(page["id"], []), mode == "annotated")
        if report is not None:
            report(index, len(pages))
    if check_pending is not None:
        check_pending()
    _draw_sheet(pdf, snapshot, comments)
    pdf.save()


def snapshot_pdf(snapshot: dict, root: Path, mode: str = "annotated") -> bytes:
    buffer = io.BytesIO()
    write_snapshot_pdf(buffer, snapshot, root, mode)
    return buffer.getvalue()
