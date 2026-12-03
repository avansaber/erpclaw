"""The logo a card sets is the logo each PDF document draws.

The card stores the held bytes and links them from the company; the hub's
branding reads them back and the PDF holds one image, the same bytes on
every render. Taking the logo off gives the plain bytes again.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json

from PIL import Image

from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import DocumentModel, render_pdf
from erpclaw_core.documents import branding as branding_of
from pdf_check import image_count


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _picture(width: int, height: int, kind: str) -> bytes:
    img = Image.new("RGB", (width, height), color=(30, 90, 160))
    for x in range(0, width, 10):
        for y in range(0, height, 10):
            img.putpixel((x, y), (200, 60, 60))
    buf = io.BytesIO()
    img.save(buf, format=kind)
    return buf.getvalue()


def _models() -> list[DocumentModel]:
    """An invoice, a credit note and a quote: the documents the logo shows on."""
    day = dt.date(2026, 11, 15)
    return [
        DocumentModel(kind="invoice", template="invoice-pdf/1", title="Invoice", number="INV-2026-00001",
                      date=day, currency="USD", file_word="Invoice",
                      references=["INV-2026-00001, dated 15 Nov 2026, due 15 Dec 2026."], currency_line=True),
        DocumentModel(kind="credit_note", template="invoice-pdf/1", title="Credit note", number="CN-2026-00001",
                      date=day, currency="USD", file_word="Credit-note",
                      references=["CN-2026-00001, dated 15 Nov 2026."], currency_line=True),
        DocumentModel(kind="estimate", template="estimate-pdf/1", title="Quote", number="EST-2026-00001",
                      date=day, currency="USD", file_word="Quote",
                      references=["EST-2026-00001, dated 15 Nov 2026, valid until 15 Dec 2026."]),
    ]


def _render_all(engine) -> list[tuple[bytes, dict]]:
    with read_only(engine) as conn:
        found = branding_of(company_ctx(conn))
    return [render_pdf(model, found) for model in _models()]


def test_png_logo_set_by_card_is_on_each_pdf_document(engine):
    owner = door.person(engine)
    plain = _render_all(engine)
    logo = _picture(200, 80, "PNG")
    _hold(engine, "logo.png", logo)
    _play(engine, owner, "set_company_logo", {"file": "logo.png"})
    with read_only(engine) as conn:
        found = branding_of(company_ctx(conn))
    assert found.logo == logo
    assert found.logo_media_type == "image/png"
    sha = hashlib.sha256(logo).hexdigest()
    assert found.logo_sha256 == sha
    first = _render_all(engine)
    again = _render_all(engine)
    for (before, _), (branded, inputs), (repeat, _) in zip(plain, first, again):
        assert image_count(before) == 0
        assert image_count(branded) == 1
        assert branded != before
        assert repeat == branded
        assert json.loads(inputs["document"])["logo"] == sha


def test_jpeg_logo_set_by_card_is_on_each_pdf_document(engine):
    owner = door.person(engine)
    logo = _picture(160, 60, "JPEG")
    _hold(engine, "mark.jpg", logo)
    _play(engine, owner, "set_company_logo", {"file": "mark.jpg"})
    sha = hashlib.sha256(logo).hexdigest()
    for branded, inputs in _render_all(engine):
        assert image_count(branded) == 1
        assert json.loads(inputs["document"])["logo"] == sha


def test_taking_the_logo_off_gives_the_plain_bytes_again(engine):
    owner = door.person(engine)
    plain = _render_all(engine)
    _hold(engine, "logo.png", _picture(120, 46, "PNG"))
    _play(engine, owner, "set_company_logo", {"file": "logo.png"})
    assert [out for out, _ in _render_all(engine)] != [out for out, _ in plain]
    card, _ = _play(engine, owner, "set_company_logo", {"remove": True})
    assert card["title"] == "Take the logo off"
    after = _render_all(engine)
    assert [out for out, _ in after] == [out for out, _ in plain]
    assert all(json.loads(inputs["document"])["logo"] == "none" for _, inputs in after)
