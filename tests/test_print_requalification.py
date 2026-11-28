import io
import math
import os
from contextlib import closing
from pathlib import Path

import pypdfium2
import pytest
from PIL import ImageChops
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from atelier.jobs import claim
from atelier.worker import process
from test_assisted_workflow import assigned_copy
from test_receipts import browser


def scan_interior(document):
    with closing(document[0]) as page:
        [image] = list(page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE]))
        x0, y0, x1, y1 = image.get_bounds()
        height = page.get_height()
        with closing(page.render(scale=2)) as bitmap:
            pixels = bitmap.to_pil().convert("RGB")
        # Exclut le filet de cadre d’un demi-point qui délimite l’image.
        roi = pixels.crop((math.ceil(2 * x0) + 2, math.ceil(2 * (height - y1)) + 2,
                           math.floor(2 * x1) - 2, math.floor(2 * (height - y0)) - 2))
    return (x0, y0, x1, y1), roi


def test_rec31_cropped_selection_projects_into_full_rotated_print(tmp_path):
    buf = io.BytesIO()
    scan = Canvas(buf)
    pdfmetrics.registerFont(TTFont("FixtureScan", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
    scan.setFont("FixtureScan", 16)
    scan.drawString(90, 690, "x₁² − 4 = 0")
    scan.drawString(90, 663, "x₁ = −2 ou x₁ = 2")
    scan.drawString(92, 632, "u₂")
    scan.line(88, 626, 120, 626)
    scan.drawString(97, 608, "3")
    scan.drawString(129, 619, "≤ ¾  et  √(x₁² + ¼) ≠ 0")
    scan.setFont("Courier", 14)
    scan.drawString(64, 235, "for n in range(10):")
    scan.drawString(64, 208, "    print(n)")
    scan.showPage()
    scan.save()
    store, copy_id, page = assigned_copy(tmp_path, raw=buf.getvalue())
    path = f"/api/v1/copies/{copy_id}"
    with browser(store) as client:
        variant = client.post(f"/api/v1/pages/{page}/variants",
                              json={"rotation": 90, "crop": [.1,.1,.5,.6], "deskew": 0})
        assert variant.status_code == 202
        with store.transaction(write=True) as conn:
            task = claim(conn)
        process(store, task)
        presets = client.get(f"/api/v1/pages/{page}/variants").json()
        identifier = presets[0]["id"]
        original = client.get(f"/api/v1/pages/{page}/image").content
        draft = client.patch(path, json={"version": 1, "regions": [{"id":"R1", "kind":"formula", "page_id":page,
                             "question":"Q1", "box":[.15,.12,.3,.3], "text":"x₁² − 4 = 0", "validated":True}]}).json()
        response = client.post(path + "/regions/R1/variant-selection",
                               json={"version": draft["copy"]["version"], "variant_id":identifier,
                                     "box":[.77,.1,.11,.55]})
        assert response.status_code == 200, response.text
        draft = response.json()["copy"]
        assert draft["regions"][0]["variant_id"] == identifier
        assert .14 < draft["regions"][0]["box"][0] < .17
        assert client.patch(f"/api/v1/pages/{page}", json={"rotation": 90, "expected_rotation": 0}).status_code == 200
        assert client.patch(f"/api/v1/pages/{page}", json={"rotation": 180, "expected_rotation": 0}).status_code == 409
        draft = client.get(path).json()["copy"]
        prior = draft["regions"][0]
        code = {"id":"R2","page_id":page, "question":"Q1", "box":[.09,.705,.36,.075],
                "kind":"code","text":"for n in range(10):\n    print(n)", "validated":True}
        formula_comment = ("Vérifier x₁² − 4 = 0 et expliquer u₂⁄3 ≤ ¾, puis √(x₁² + ¼) ≠ 0. "
                           + "La conclusion doit être justifiée dans le contexte de l’exercice. " * 15)
        edited = client.patch(path, json={"version":draft["version"], "regions":[
                              {**prior, "validated":True, "presentation":"x=500", "presentation_disputed":True}, code],
                              "annotations":[{"id":"A1","region_id":"R1","criterion_id":"C1","text":formula_comment},
                                             {"id":"A2","region_id":"R2","text":"for n in range(10):\n    print(n)"}]}).json()["copy"]
        decided = client.post(path + "/decisions", json={"version":edited["version"], "criterion_id":"C1",
                              "points":"1.5", "region_id":"R1","motive":"L’équation est lue et examinée."}).json()["copy"]
        confirmed = client.post(path + "/annotations/A1/confirm", json={"version":decided["version"]})
        assert confirmed.status_code == 200, confirmed.text
        result = confirmed.json()["copy"]
        final = client.post(path + "/finalize", json={"version":result["version"]})
        assert final.json()["score"]["grade"] == "15.00", final.text
        assert client.get(f"/api/v1/pages/{page}/image").content == original
        scans = {}
        for mode in ("annotated", "dossier"):
            response = client.get(path + "/export", params={"mode": mode})
            assert response.status_code == 200
            with pypdfium2.PdfDocument(response.content) as doc:
                assert len(doc) == 2
                scans[mode] = scan_interior(doc)
                red, _, blue = scans[mode][1].split()
                assert ImageChops.difference(red, blue).getextrema()[1] <= 4, (
                    "Un repère traverse les pixels gris du scan."
                )
                entries = []
                for index in range(len(doc)):
                    page_object = doc[index]
                    text_page = page_object.get_textpage()
                    entries.append(text_page.get_text_range())
                    text_page.close()
                    page_object.close()
                text = "\n".join(entries)
                assert "15,00 / 20" in text and "for n in range(10):" in text
                assert "x₁² − 4 = 0" in text and "u₂⁄3 ≤ ¾" in text and "√(x₁² + ¼) ≠ 0" in text
                assert "Critère C1" in entries[1]
                assert "x=500" not in text
                assert "Repère 1" in entries[1] and "Repère 2" in entries[1]
            if proof := os.environ.get("ATELIER_PRINT_PROOF"):
                output = Path(proof)
                output.mkdir(parents=True, exist_ok=True)
                (output / f"REC-31-suite-{mode}.pdf").write_bytes(response.content)
        assert scans["annotated"][0] == pytest.approx(scans["dossier"][0])
        assert ImageChops.difference(scans["annotated"][1], scans["dossier"][1]).getbbox() is None
