import io

from PIL import Image, ImageDraw, ImageFont


def test_offline_ocr_returns_a_reviewable_region_from_real_pixels():
    try:
        from atelier.local_ocr import read_page
    except ImportError as exc:
        raise AssertionError("La lecture locale doit être disponible") from exc
    image = Image.new("RGB", (1000, 300), "white")
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 58)
    ImageDraw.Draw(image).text((40, 80), "DEMONSTRATION FICTIVE", fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    regions = read_page(buffer.getvalue(), 42, (1000, 300), "Q1")
    assert any("FICTIVE" in region["text"] for region in regions)
    for region in regions:
        assert region["page_id"] == "42"
        assert region["issue"]
        assert 0 < region["box"][2] <= 1
