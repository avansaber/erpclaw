"""The invoice and the estimate mail their PDF.

The email card shows the PDF's name, size and sha; on approval the commit
renders again, stores the file with its render inputs, and queues the mail
with the PDF part through the multipart mail. A payment between the card
and the approval remakes the card.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import door, outbox
from erpclaw_core import models as m

from pdf_text import flat
from conftest import PG_URL


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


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


def _parts(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().all()
        found = conn.execute(select(m.outbox_attachment).where(
            m.outbox_attachment.c.outbox_id.in_(oid))).mappings().all() if oid else []
    return [dict(p) for p in found]


def _file_rows(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.file_object).where(
            m.file_object.c.voucher_type == voucher_type,
            m.file_object.c.voucher_id == voucher_id)).mappings().all()]


def _deliver(eng, monkeypatch):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    return outbox.deliver_pending(eng)


def _mail_of(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().first()
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes()
    return BytesParser(policy=policy.default).parsebytes(raw)


def test_email_invoice_card_shows_the_pdf_and_queues_its_part(engine, monkeypatch):
    owner = _owner(engine)
    inv = _invoice(engine)
    card, posted = _play(engine, owner, "email_invoice", {"invoice": inv["number"]})
    name = f"Invoice-{inv['number']}.pdf"
    pdf_rows = [value for label, value in _rows(card) if label == "PDF"]
    assert len(pdf_rows) == 1, _rows(card)
    assert pdf_rows[0].startswith(f"{name} (") and ", PDF, sha " in pdf_rows[0]
    tail = pdf_rows[0].rsplit("sha ", 1)[1]
    assert tail.endswith("...)") and len(tail) == 12 + 4, tail
    assert posted["data"] == {"number": inv["number"], "to": "billing@acme.example"}
    stored = _file_rows(engine, "sales_invoice", inv["id"])
    assert len(stored) == 1
    assert stored[0]["media_type"] == "application/pdf"
    assert stored[0]["size"] > 0
    inputs = json.loads(stored[0]["render_inputs"])
    assert inputs["template"] == "invoice-pdf/1" and inputs["fpdf2"] == "2.9.0"
    assert len(inputs["font"]) == 64 and inputs["document"]
    parts = _parts(engine, inv["number"])
    assert len(parts) == 1
    assert parts[0]["name"] == name and parts[0]["sha256"] == stored[0]["sha256"]
    assert parts[0]["file_id"] == stored[0]["id"]
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, inv["number"])
    assert mail.is_multipart()
    found = [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()]
    assert [n for n, _ in found] == [name]
    assert hashlib.sha256(found[0][1]).hexdigest() == stored[0]["sha256"]
    assert f"Invoice {inv['number']} from Stark Manufacturing" in mail["Subject"]


def test_email_invoice_without_the_pdf_sends_no_part(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    card, _ = _play(engine, owner, "email_invoice",
                    {"invoice": inv["number"], "attach_pdf": False})
    assert [lb for lb, _ in _rows(card) if lb == "PDF"] == []
    assert _parts(engine, inv["number"]) == []
    assert _file_rows(engine, "sales_invoice", inv["id"]) == []


def test_email_estimate_attaches_its_pdf(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = created["data"]["number"]
    card, posted = _play(engine, owner, "email_estimate", {"estimate": number})
    name = f"Quote-{number}.pdf"
    pdf_rows = [value for label, value in _rows(card) if label == "PDF"]
    assert len(pdf_rows) == 1 and pdf_rows[0].startswith(f"{name} (")
    assert posted["data"] == {"number": number, "to": "payables@hooli.example"}
    parts = _parts(engine, number)
    assert len(parts) == 1 and parts[0]["name"] == name
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, number)
    found = [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()]
    assert [n for n, _ in found] == [name]
    assert hashlib.sha256(found[0][1]).hexdigest() == parts[0]["sha256"]
    assert "Quote" in flat(found[0][1])


def test_same_invoice_emailed_twice_reuses_the_stored_row(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _play(engine, owner, "email_invoice", {"invoice": inv["number"]})
    _play(engine, owner, "email_invoice", {"invoice": inv["number"]})
    stored = _file_rows(engine, "sales_invoice", inv["id"])
    assert len(stored) == 1
    parts = _parts(engine, inv["number"])
    assert len(parts) == 2
    assert {p["file_id"] for p in parts} == {stored[0]["id"]}


def test_payment_between_card_and_approval_remakes_the_card(engine):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = posted["data"]["number"]
    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    _play(engine, owner, "record_payment", {"invoice": number, "amount": "10.00"})
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert _parts(engine, number) == []
    posted = door.approve(engine, fresh["card_id"], fresh["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert len(_parts(engine, number)) == 1
