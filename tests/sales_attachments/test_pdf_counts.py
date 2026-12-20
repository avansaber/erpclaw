"""The 10 MB check at the card counts the invoice PDF.

Owner files a little under 10 MB pass the card today, the person says Yes,
and the send then refuses the mail (its PDF included) with message_refused.
After the fix the card refuses that mail before anything is approved, naming
the PDF in the refusal, and the same files go with attach_pdf false.
"""
from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import door, outbox
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from erpclaw_core.outbox import OutboundAttachment
from erpclaw_core.plugins import call_service
from erpclaw_sales.attachments import MAX_MAIL_BYTES, fmt_size

from test_email_smtp_connector import MSG, call  # noqa: F401 (the fake server below)
from test_email_smtp_connector import certificates, smtp_server  # noqa: F401 (fixtures, registered by import)
from file_samples import PDF, PNG
from conftest import PG_URL

MI = 1024 * 1024


def _play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _owner(eng):
    return door.person(eng)


def _invoice(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).mappings().one())


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def _outbox_parts(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().all()
        parts = conn.execute(select(m.outbox_attachment).where(
            m.outbox_attachment.c.outbox_id.in_(oid))).mappings().all() if oid else []
    return [dict(p) for p in parts]


def _deliver(eng, monkeypatch):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    return outbox.deliver_pending(eng)


def _mail_of(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().first()
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes()
    return BytesParser(policy=policy.default).parsebytes(raw)


def _big(kind: bytes, size: int, tag: int) -> bytes:
    assert size <= 10 * MI
    pad = size - len(kind) - 1
    return kind + bytes((tag,)) + b"\0" * pad


def _render(eng, number):
    """The document's PDF as the mail renders it: the same bytes for the same document."""
    with eng.connect() as conn:
        return call_service(company_ctx(conn), "sales", "sales_documents.render_pdf", {"number": number})


def test_invoice_files_over_10_mb_with_the_pdf_are_refused_at_the_card(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    number = inv["number"]
    pdf = _render(engine, number)
    assert pdf["name"] == f"Invoice-{number}.pdf"
    total = MAX_MAIL_BYTES - pdf["size"] // 2
    assert total < MAX_MAIL_BYTES < total + pdf["size"]  # the files alone pass, with the PDF they do not
    size_a, size_b = total // 2, total - total // 2
    _hold(engine, "report.pdf", _big(PDF, size_a, 21))
    _hold(engine, "photo.png", _big(PNG, size_b, 22))
    _play(engine, owner, "attach_files", {"document": number})
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number})
    assert refused["code"] == "attachments_too_large"
    text = refused["text"]
    assert text.startswith(f"Invoice {number}:")
    assert f"report.pdf ({fmt_size(size_a)})" in text
    assert f"photo.png ({fmt_size(size_b)})" in text
    assert f"{pdf['name']} ({fmt_size(pdf['size'])})" in text
    assert f"{fmt_size(total + pdf['size'])} with the PDF" in text
    assert _outbox_parts(engine, number) == []


def test_invoice_same_files_without_the_pdf_give_a_card(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    number = inv["number"]
    pdf = _render(engine, number)
    total = MAX_MAIL_BYTES - pdf["size"] // 2
    size_a, size_b = total // 2, total - total // 2
    _hold(engine, "report.pdf", _big(PDF, size_a, 23))
    _hold(engine, "photo.png", _big(PNG, size_b, 24))
    _play(engine, owner, "attach_files", {"document": number})
    card, posted = _play(engine, owner, "email_invoice", {"invoice": number, "attach_pdf": False})
    rows = _rows(card)
    assert ("Files", f"2 files, {fmt_size(total)} together") in rows
    assert [lb for lb, _ in rows if lb == "PDF"] == []
    assert posted["data"] == {"number": number, "to": "billing@acme.example"}
    parts = _outbox_parts(engine, number)
    assert sorted(p["name"] for p in parts) == ["photo.png", "report.pdf"]


def test_quote_files_over_10_mb_with_the_pdf_are_refused_at_the_card(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    pdf = _render(engine, number)
    assert pdf["name"] == f"Quote-{number}.pdf"
    total = MAX_MAIL_BYTES - pdf["size"] // 2
    assert total < MAX_MAIL_BYTES < total + pdf["size"]  # the files alone pass, with the PDF they do not
    size_a, size_b = total // 2, total - total // 2
    _hold(engine, "report.pdf", _big(PDF, size_a, 25))
    _hold(engine, "photo.png", _big(PNG, size_b, 26))
    _play(engine, owner, "attach_files", {"document": number})
    refused = _refuse(engine, owner, "email_estimate", {"estimate": number})
    assert refused["code"] == "attachments_too_large"
    text = refused["text"]
    assert text.startswith(f"Quote {number}:")
    assert f"report.pdf ({fmt_size(size_a)})" in text
    assert f"photo.png ({fmt_size(size_b)})" in text
    assert f"{pdf['name']} ({fmt_size(pdf['size'])})" in text
    assert f"{fmt_size(total + pdf['size'])} with the PDF" in text
    assert _outbox_parts(engine, number) == []


def test_quote_same_files_without_the_pdf_give_a_card(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    pdf = _render(engine, number)
    total = MAX_MAIL_BYTES - pdf["size"] // 2
    size_a, size_b = total // 2, total - total // 2
    _hold(engine, "report.pdf", _big(PDF, size_a, 27))
    _hold(engine, "photo.png", _big(PNG, size_b, 28))
    _play(engine, owner, "attach_files", {"document": number})
    card, posted = _play(engine, owner, "email_estimate", {"estimate": number, "attach_pdf": False})
    rows = _rows(card)
    assert ("Files", f"2 files, {fmt_size(total)} together") in rows
    assert [lb for lb, _ in rows if lb == "PDF"] == []
    assert posted["data"] == {"number": number, "to": "payables@hooli.example"}
    parts = _outbox_parts(engine, number)
    assert sorted(p["name"] for p in parts) == ["photo.png", "report.pdf"]


def test_invoice_files_exactly_filling_10_mb_with_the_pdf_give_a_card_and_deliver(
        engine, monkeypatch, smtp_server, certificates):
    owner = _owner(engine)
    inv = _invoice(engine)
    number = inv["number"]
    pdf = _render(engine, number)
    total = MAX_MAIL_BYTES - pdf["size"]
    size_a, size_b = total // 2, total - total // 2
    data_a, data_b = _big(PDF, size_a, 29), _big(PNG, size_b, 30)
    _hold(engine, "report.pdf", data_a)
    _hold(engine, "photo.png", data_b)
    _play(engine, owner, "attach_files", {"document": number})
    card, _ = _play(engine, owner, "email_invoice", {"invoice": number})
    rows = _rows(card)
    assert ("Files", f"2 files, {fmt_size(total)} together") in rows
    pdf_rows = [v for lb, v in rows if lb == "PDF"]
    assert len(pdf_rows) == 1 and pdf_rows[0].startswith(f"{pdf['name']} (")
    # the queued mail holds the files and the PDF: exactly 10 MB, which both sides accept
    parts = _outbox_parts(engine, number)
    assert len(parts) == 3
    with engine.connect() as conn:
        sizes = [conn.execute(select(m.file_object.c.size).where(
            m.file_object.c.id == p["file_id"])).scalar_one() for p in parts]
    assert sum(sizes) == MAX_MAIL_BYTES
    # the send side takes the same bytes: accepted, not message_refused
    pdf_bytes = base64.b64decode(pdf["pdf"])
    assert len(pdf_bytes) == pdf["size"]
    attachments = (
        OutboundAttachment("report.pdf", "application/pdf", hashlib.sha256(data_a).hexdigest(), data_a),
        OutboundAttachment("photo.png", "image/png", hashlib.sha256(data_b).hexdigest(), data_b),
        OutboundAttachment(pdf["name"], "application/pdf", pdf["sha256"], pdf_bytes),
    )
    assert sum(len(a.data) for a in attachments) == MAX_MAIL_BYTES
    with smtp_server() as fake:
        result = call(fake, certificates, msg=replace(MSG, attachments=attachments))
    assert (result.stage, result.kind) == ("after_data", "accepted"), result
    # and the mail is delivered with its three parts
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, number)
    assert f"Invoice {number} from Stark Manufacturing" in mail["Subject"]
    found = sorted(p.get_filename() for p in mail.iter_attachments())
    assert found == sorted([pdf["name"], "photo.png", "report.pdf"])


def test_invoice_files_over_10_mb_without_the_pdf_refuse_with_todays_text(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    number = inv["number"]
    _hold(engine, "big-six.pdf", _big(PDF, 6 * MI, 31))
    _hold(engine, "big-five.png", _big(PNG, 5 * MI, 32))
    _play(engine, owner, "attach_files", {"document": number})
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number, "attach_pdf": False})
    assert refused["code"] == "attachments_too_large"
    with engine.connect() as conn:
        kept = core_attachments.files_for(company_ctx(conn), "sales_invoice", inv["id"])
    total = sum(f["size"] for f in kept)
    each = ", ".join(f"{f['name']} ({fmt_size(f['size'])})" for f in kept)
    expected = (f"Invoice {number}: the {len(kept)} files are {fmt_size(total)} together, over the 10 MB a mail "
                f"holds: {each}. Send without the files, or remove one first; nothing was changed.")
    assert refused["text"] == expected
    assert "with the PDF" not in refused["text"]
    assert f"Invoice-{number}.pdf" not in refused["text"]
    assert _outbox_parts(engine, number) == []
