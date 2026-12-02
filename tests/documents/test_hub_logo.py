"""Same inputs give same bytes; the logo fits its box and names its digest."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json

from erpclaw_core.documents import Branding, DocumentModel, render_pdf
from erpclaw_core.documents.pdf import logo_size
from pdf_check import flat, image_count


def _model() -> DocumentModel:
    return DocumentModel(
        kind="invoice",
        template="invoice-pdf/1",
        title="Invoice",
        number="INV-2026-00001",
        date=dt.date(2026, 11, 15),
        currency="USD",
        file_word="Invoice",
        references=["INV-2026-00001, dated 15 Nov 2026, due 15 Dec 2026."],
        currency_line=True,
        closing=True,
    )


def _branding(logo: bytes | None = None, media: str | None = None) -> Branding:
    if logo is None:
        return Branding(company_name="Harbor Dental", profile={}, paper="A4")
    return Branding(
        company_name="Harbor Dental",
        profile={},
        paper="A4",
        logo=logo,
        logo_sha256=hashlib.sha256(logo).hexdigest(),
        logo_media_type=media,
    )


def _picture(width: int, height: int, kind: str) -> bytes:
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(30, 90, 160))
    for x in range(0, width, 10):
        for y in range(0, height, 10):
            img.putpixel((x, y), (200, 60, 60))
    buf = io.BytesIO()
    img.save(buf, format=kind)
    return buf.getvalue()


def test_same_model_twice_same_bytes():
    model, branding = _model(), _branding()
    first, _ = render_pdf(model, branding)
    second, _ = render_pdf(model, branding)
    assert first == second
    assert image_count(first) == 0


def test_png_logo_one_image_same_twice():
    model = _model()
    plain, _ = render_pdf(model, _branding())
    logo = _picture(200, 80, "PNG")
    branded = _branding(logo, "image/png")
    first, inputs = render_pdf(model, branded)
    second, _ = render_pdf(model, branded)
    assert first == second
    assert image_count(first) == 1
    assert first != plain
    assert "Harbor Dental" in flat(first)
    doc = json.loads(inputs["document"])
    assert doc["logo"] == hashlib.sha256(logo).hexdigest()


def test_jpeg_logo_one_image_same_twice():
    model = _model()
    logo = _picture(200, 80, "JPEG")
    branded = _branding(logo, "image/jpeg")
    first, inputs = render_pdf(model, branded)
    second, _ = render_pdf(model, branded)
    assert first == second
    assert image_count(first) == 1
    doc = json.loads(inputs["document"])
    assert doc["logo"] == hashlib.sha256(logo).hexdigest()


def test_tall_and_wide_fit_box():
    wide_w, wide_h = logo_size(400, 50)
    assert wide_w == 32.0 and wide_h < 12.0
    assert abs(wide_w / wide_h - 400 / 50) < 1e-9
    tall_w, tall_h = logo_size(50, 400)
    assert tall_h == 12.0 and tall_w < 32.0
    assert abs(tall_w / tall_h - 50 / 400) < 1e-9
    model = _model()
    for width, height in ((400, 50), (50, 400)):
        logo = _picture(width, height, "PNG")
        first, _ = render_pdf(model, _branding(logo, "image/png"))
        second, _ = render_pdf(model, _branding(logo, "image/png"))
        assert first == second
        assert image_count(first) == 1


def test_no_logo_gives_plain_bytes():
    model = _model()
    plain, _ = render_pdf(model, _branding())
    logo = _picture(120, 46, "PNG")
    with_logo, _ = render_pdf(model, _branding(logo, "image/png"))
    assert with_logo != plain
    again, inputs = render_pdf(model, _branding())
    assert again == plain
    assert json.loads(inputs["document"])["logo"] == "none"
