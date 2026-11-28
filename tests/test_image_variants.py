import io

import pytest
from PIL import Image, ImageDraw

from atelier.documents import DocumentError
from atelier.image_variants import prepare_variant


def marked_scan():
    drawing = Image.new("RGB", (320, 240), (225, 225, 225))
    painter = ImageDraw.Draw(drawing)
    painter.rectangle((91, 63, 111, 83), fill=(95, 95, 95))
    painter.rectangle((209, 175, 235, 196), fill=(45, 105, 165))
    exif = Image.Exif()
    exif[270] = "Document fictif avec métadonnée"
    buffer = io.BytesIO()
    drawing.save(buffer, "JPEG", quality=96, exif=exif)
    return buffer.getvalue()


def project(matrix, point):
    x, y = point
    return tuple(row[0] * x + row[1] * y + row[2] for row in matrix[:2])


def test_rotates_scan_clockwise_and_projects_the_exact_region():
    result = prepare_variant(marked_scan(), rotation=90)
    assert (result["width"], result["height"]) == (240, 320)
    sample = (101 / 320, 73 / 240)
    point = project(result["transform"], sample)
    assert point == pytest.approx((1 - sample[1], sample[0]))
    with Image.open(io.BytesIO(result["jpeg"])) as image:
        pixel = image.getpixel((round(point[0] * image.width), round(point[1] * image.height)))
        assert max(pixel) < 110
        assert not image.getexif()
    assert b"Exif" not in result["jpeg"]


def test_crop_and_deskew_transform_tracks_a_mark_and_is_reversible():
    result = prepare_variant(marked_scan(), rotation=270, crop=[.103, .182, .7, .65], deskew=7.5)
    assert result["source_crop"] == pytest.approx((32 / 320, 43 / 240, 225 / 320, 157 / 240))
    first_mark = (101 / 320, 73 / 240)
    point = project(result["transform"], first_mark)
    assert project(result["inverse_transform"], point) == pytest.approx(first_mark)
    for vertex in [(32 / 320, 43 / 240), (257 / 320, 200 / 240)]:
        assert all(0 <= coord <= 1 for coord in project(result["transform"], vertex))
    with Image.open(io.BytesIO(result["jpeg"])) as image:
        assert image.size == (result["width"], result["height"])
        pixel = image.getpixel((round(point[0] * image.width), round(point[1] * image.height)))
        assert max(pixel) < 110
        assert min(image.getpixel((0, 0))) > 250


def test_positive_deskew_turns_clockwise_and_does_not_clip_the_canvas():
    result = prepare_variant(marked_scan(), deskew=5)
    assert result["width"] > 320
    assert result["height"] > 240
    assert project(result["transform"], (.25, .50))[1] < .5
    assert project(result["transform"], (.75, .50))[1] > .5


def test_contrast_changes_lightness_but_not_coordinates():
    raw = marked_scan()
    result = prepare_variant(raw, contrast=1.3)
    assert result["transform"] == [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    with Image.open(io.BytesIO(result["jpeg"])) as image:
        assert max(image.getpixel((101, 73))) < 88
    with Image.open(io.BytesIO(raw)) as original:
        assert max(original.getpixel((101, 73))) > 90


@pytest.mark.parametrize("parameters", [
    {"rotation": 45}, {"rotation": True}, {"deskew": 11},
    {"deskew": float("nan")}, {"contrast": 2}, {"crop": [.8, .8, .3, .3]},
])
def test_invalid_variant_parameters_are_refused(parameters):
    with pytest.raises(DocumentError):
        prepare_variant(marked_scan(), **parameters)
