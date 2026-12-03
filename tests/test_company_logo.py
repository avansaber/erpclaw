"""The company logo set by a card, through the door.

A PNG or JPEG held upload becomes the logo on an approved card; any other
held type, an oversize file, oversize pixels, or a damaged image is refused
and changes nothing. Removal takes the link off; the stored bytes stay.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from io import BytesIO

from PIL import Image
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx, now
from erpclaw_core.plugins import Plugin

import service_plugins
from file_samples import PDF, PNG

CSV = b"name,amount\nacme,12.50\n"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _owner(eng):
    return door.person(eng)


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def _logo(eng):
    with eng.connect() as conn:
        row = conn.execute(select(m.company.c.logo_sha256,
                                  m.company.c.logo_media_type)).mappings().one()
        return row["logo_sha256"], row["logo_media_type"]


def _held_ids(eng, person="owner"):
    with eng.connect() as conn:
        return [r for (r,) in conn.execute(select(m.upload.c.id).where(
            m.upload.c.person == person)).all()]


def _jpeg_bytes(width=1, height=1):
    buf = BytesIO()
    Image.new("RGB", (width, height), color=(200, 30, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def _png_bytes(width=1, height=1):
    buf = BytesIO()
    Image.new("RGB", (width, height), color=(30, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _csv_reader(monkeypatch, engine):
    plugin = Plugin(manifest=service_plugins.manifest("csv_reader", upload_types=["text/csv"]),
                    kind="business-module", artifact_digest="0" * 64)
    service_plugins.install(monkeypatch, engine, plugin)


def test_png_logo_card_rows_and_commit(engine):
    owner = _owner(engine)
    data = _png_bytes()
    _hold(engine, "logo.png", data)
    card, posted = _play(engine, owner, "set_company_logo", {"file": "logo.png"})
    assert card["title"] == "Set the company logo"
    rows = _rows(card)
    assert ("File", f"logo.png ({len(data)} bytes, PNG)") in rows
    assert ("Pixels", "1 by 1") in rows
    assert ("Shows on", "each PDF document from now on: invoices, credit notes and quotes; "
                        "a document already sent keeps its own copy") in rows
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert posted["data"] == {"name": "Stark Manufacturing"}
    assert posted["ledger"] == []
    assert posted["text"] == "Saved the logo of Stark Manufacturing."
    sha, media = _logo(engine)
    assert sha == hashlib.sha256(data).hexdigest()
    assert media == "image/png"
    assert _held_ids(engine) == []


def test_jpeg_logo_sets_type(engine):
    owner = _owner(engine)
    data = _jpeg_bytes()
    _hold(engine, "mark.jpg", data)
    _card, posted = _play(engine, owner, "set_company_logo", {"file": "mark.jpg"})
    assert posted["data"] == {"name": "Stark Manufacturing"}
    sha, media = _logo(engine)
    assert media == "image/jpeg"
    with engine.connect() as conn:
        stored = conn.execute(select(m.file_object.c.sha256).where(
            m.file_object.c.voucher_type == "company_logo")).scalars().all()
    assert sha in stored


def test_pdf_type_refused_and_kept(engine):
    owner = _owner(engine)
    row = _hold(engine, "logo.pdf", PDF)
    refused = _refuse(engine, owner, "set_company_logo", {"file": "logo.pdf"})
    assert refused["code"] == "logo_type_refused", refused
    assert refused["text"] == "A logo is a PNG or JPEG file; logo.pdf is a PDF file. Nothing was changed."
    assert _held_ids(engine) == [row["id"]]
    assert _logo(engine) == (None, None)


def test_csv_type_refused_and_kept(engine, monkeypatch):
    owner = _owner(engine)
    _csv_reader(monkeypatch, engine)
    row = _hold(engine, "data.csv", CSV)
    assert row["media_type"] == "text/csv"
    refused = _refuse(engine, owner, "set_company_logo", {"file": "data.csv"})
    assert refused["code"] == "logo_type_refused", refused
    assert refused["text"] == "A logo is a PNG or JPEG file; data.csv is a CSV file. Nothing was changed."
    assert _held_ids(engine) == [row["id"]]
    assert _logo(engine) == (None, None)


def test_large_file_refused(engine):
    owner = _owner(engine)
    big = bytes((0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)) + b"\x00" * (1048576 + 1 - 8)
    assert len(big) == 1048577
    _hold(engine, "big.png", big)
    refused = _refuse(engine, owner, "set_company_logo", {"file": "big.png"})
    assert refused["code"] == "logo_too_large", refused
    assert _held_ids(engine) != []


def test_large_pixels_refused(engine):
    owner = _owner(engine)
    wide = _png_bytes(2001, 1)
    _hold(engine, "wide.png", wide)
    refused = _refuse(engine, owner, "set_company_logo", {"file": "wide.png"})
    assert refused["code"] == "logo_too_large", refused
    assert "2001 by 1" in refused["text"]


def test_damaged_png_refused(engine):
    owner = _owner(engine)
    broken = PNG[:30]
    _hold(engine, "broken.png", broken)
    refused = _refuse(engine, owner, "set_company_logo", {"file": "broken.png"})
    assert refused["code"] == "logo_unreadable", refused
    assert _held_ids(engine) != []


def test_unknown_name_refused_with_held_names(engine):
    owner = _owner(engine)
    _hold(engine, "logo.png", _png_bytes())
    refused = _refuse(engine, owner, "set_company_logo", {"file": "missing.png"})
    assert refused["code"] == "upload_unknown", refused
    labels = [c.get("label") for c in (refused.get("choices") or [])]
    assert "logo.png" in labels


def test_latest_of_two_holds_with_one_name_wins(engine):
    owner = _owner(engine)
    jpeg = _jpeg_bytes()
    first = _hold(engine, "logo.png", _png_bytes())
    second = _hold(engine, "logo.png", jpeg)
    with engine.begin() as conn:
        at = now()
        conn.execute(m.upload.update().where(m.upload.c.id == first["id"]).values(
            created_at=at, expires_at=at + dt.timedelta(hours=24)))
        later = at + dt.timedelta(seconds=1)
        conn.execute(m.upload.update().where(m.upload.c.id == second["id"]).values(
            created_at=later, expires_at=later + dt.timedelta(hours=24)))
    card = door.act(engine, "set_company_logo", {"file": "logo.png"}, owner)
    assert card["kind"] == "card", card
    assert ("File", f"logo.png ({len(jpeg)} bytes, JPEG)") in _rows(card)


def test_both_and_neither_refused(engine):
    owner = _owner(engine)
    _hold(engine, "logo.png", _png_bytes())
    refused = _refuse(engine, owner, "set_company_logo", {"file": "logo.png", "remove": True})
    assert refused["code"] == "invalid_field", refused
    refused = _refuse(engine, owner, "set_company_logo", {})
    assert refused["code"] == "invalid_field", refused


def test_remove_card_takes_logo_off_and_keeps_bytes(engine):
    owner = _owner(engine)
    _hold(engine, "logo.png", _png_bytes())
    _play(engine, owner, "set_company_logo", {"file": "logo.png"})
    sha_before, _media = _logo(engine)
    assert sha_before is not None
    card, posted = _play(engine, owner, "set_company_logo", {"remove": True})
    assert card["title"] == "Take the logo off"
    assert posted["data"] == {"name": "Stark Manufacturing"}
    sha, media = _logo(engine)
    assert sha is None and media is None
    with engine.connect() as conn:
        kept = conn.execute(select(m.file_object.c.id).where(
            m.file_object.c.sha256 == sha_before)).first()
    assert kept is not None


def test_remove_with_no_logo_refused(engine):
    owner = _owner(engine)
    refused = _refuse(engine, owner, "set_company_logo", {"remove": True})
    assert refused["code"] == "no_logo", refused
