"""Invoice and quote mails with their files, through the door.

The email card lists the document's files and the total size; over 10 MB together the card refuses before
approval. After approval the mail lands in the mail folder with its parts.
"""
from __future__ import annotations

import hashlib
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import door, outbox
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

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


def _invoice(eng, status=("submitted", "partly_paid", "paid")):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(status)).order_by(t.invoice.c.number).limit(1)).mappings().one())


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


def test_email_invoice_with_two_files_lists_them_and_the_total(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    card, posted = _play(engine, owner, "email_invoice", {"invoice": inv["number"], "attach_pdf": False})
    rows = _rows(card)
    assert ("File", f"contract.pdf ({len(PDF)} bytes, PDF)") in rows
    assert ("File", f"site.png ({len(PNG)} bytes, PNG)") in rows
    assert ("Files", f"2 files, {len(PDF) + len(PNG)} bytes together") in rows
    assert posted["data"] == {"number": inv["number"], "to": "billing@acme.example"}
    parts = _outbox_parts(engine, inv["number"])
    assert sorted(p["name"] for p in parts) == ["contract.pdf", "site.png"]
    assert {p["sha256"] for p in parts} == {hashlib.sha256(PDF).hexdigest(),
                                            hashlib.sha256(PNG).hexdigest()}


def test_invoice_mail_with_two_files_lands_in_the_folder_with_its_parts(engine, monkeypatch):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    _play(engine, owner, "email_invoice", {"invoice": inv["number"], "attach_pdf": False})
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, inv["number"])
    assert mail.is_multipart()
    found = [(p.get_filename(), p.get_content_type(), p.get_content()) for p in mail.iter_attachments()]
    assert [(n, t) for n, t, _ in found] == [("contract.pdf", "application/pdf"),
                                             ("site.png", "image/png")]
    assert found[0][2] == PDF and found[1][2] == PNG
    assert f"Invoice {inv['number']} from Stark Manufacturing" in mail["Subject"]


def test_email_invoice_without_files_has_no_file_rows(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    card, _ = _play(engine, owner, "email_invoice", {"invoice": inv["number"], "attach_pdf": False})
    assert [lb for lb, _ in _rows(card) if lb in ("File", "Files")] == []
    assert _outbox_parts(engine, inv["number"]) == []


def test_email_invoice_without_the_files_leaves_them_out(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    card, _ = _play(engine, owner, "email_invoice",
                    {"invoice": inv["number"], "attach_files": False, "attach_pdf": False})
    rows = _rows(card)
    assert [lb for lb, _ in rows if lb == "File"] == []
    total = len(PDF) + len(PNG)
    assert ("Files", f"Left out as you asked: 2 files ({total} bytes together) stay with the invoice.") in rows
    assert _outbox_parts(engine, inv["number"]) == []


def test_email_estimate_mirrors_the_invoice_mail(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = created["data"]["number"]
    card, posted = _play(engine, owner, "email_estimate", {"estimate": number, "attach_pdf": False})
    rows = _rows(card)
    assert ("To", "payables@hooli.example") in rows
    assert ("Email subject", f"Quote {number} from Stark Manufacturing") in rows
    assert ("Email body", f"Please find quote {number} below.") in rows
    assert ("Email body", "Total: 56.00 USD") in rows
    assert [lb for lb, _ in rows if lb in ("File", "Files")] == []
    assert card["title"] == "Email a quote"
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert posted["text"] == f"Queued quote {number} to payables@hooli.example."
    assert posted["data"] == {"number": number, "to": "payables@hooli.example"}
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, number)
    assert not mail.is_multipart()
    assert f"Quote {number} from Stark Manufacturing" in mail["Subject"]
    assert "Valid till:" in mail.get_content()


def test_email_estimate_with_files_sends_their_parts(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number})
    card, _ = _play(engine, owner, "email_estimate", {"estimate": number, "attach_pdf": False})
    assert ("File", f"contract.pdf ({len(PDF)} bytes, PDF)") in _rows(card)
    assert ("Files", f"1 file, {len(PDF)} bytes") in _rows(card)
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, number)
    found = [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()]
    assert found == [("contract.pdf", PDF)]


def test_email_estimate_without_the_files_leaves_them_out(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number})
    card, _ = _play(engine, owner, "email_estimate", {"estimate": number, "attach_files": False, "attach_pdf": False})
    assert ("Files", f"Left out as you asked: 1 file ({len(PDF)} bytes together) stays with the quote.") \
        in _rows(card)
    assert _outbox_parts(engine, number) == []


def test_files_over_10_mb_together_are_refused_at_the_card(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    six, five = _big(PDF, 6 * MI, 1), _big(PNG, 5 * MI, 2)
    _hold(engine, "big-six.pdf", six)
    _hold(engine, "big-five.png", five)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    refused = _refuse(engine, owner, "email_invoice", {"invoice": inv["number"]})
    assert refused["code"] == "attachments_too_large"
    assert "11 MB" in refused["text"]
    assert "big-six.pdf (6 MB)" in refused["text"] and "big-five.png (5 MB)" in refused["text"]
    # without the files the same mail goes
    _play(engine, owner, "email_invoice", {"invoice": inv["number"], "attach_files": False, "attach_pdf": False})
    assert _outbox_parts(engine, inv["number"]) == []


def test_exactly_10_mb_of_files_gives_a_card(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    five_a, five_b = _big(PDF, 5 * MI, 3), _big(PNG, 5 * MI, 4)
    _hold(engine, "five-a.pdf", five_a)
    _hold(engine, "five-b.png", five_b)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    card, _ = _play(engine, owner, "email_invoice", {"invoice": inv["number"], "attach_pdf": False})
    assert ("Files", "2 files, 10 MB together") in _rows(card)
    assert len(_outbox_parts(engine, inv["number"])) == 2


def test_quote_files_just_over_10_mb_are_refused(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    _hold(engine, "five-a.pdf", _big(PDF, 5 * MI, 5))
    _hold(engine, "five-b.png", _big(PNG, 5 * MI + 1, 6))
    _play(engine, owner, "attach_files", {"document": number})
    refused = _refuse(engine, owner, "email_estimate", {"estimate": number})
    assert refused["code"] == "attachments_too_large"
    assert "five-a.pdf" in refused["text"] and "five-b.png" in refused["text"]


def test_email_estimate_refusals_match_the_invoice_ones(engine):
    owner = _owner(engine)
    refused = _refuse(engine, owner, "email_estimate", {"estimate": "EST-2026-00999"})
    assert refused["code"] == "estimate_unknown"
    _play(engine, owner, "add_customer", {"name": "No Mail"})
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "No Mail", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    refused = _refuse(engine, owner, "email_estimate", {"estimate": created["data"]["number"]})
    assert refused["code"] == "email_missing"
    assert refused["next_action"] == "change_customer"


def test_email_estimate_without_mail_set_up_is_refused(engine):
    from conftest import drop_everything, empty_books

    from erpclaw_core import db, setup

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "No Mail Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        # the folder connector stays off: mail is not set up
        with eng.begin() as conn:
            conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == "email_folder"))
        _play(eng, owner, "add_customer", {"name": "Hooli", "email": "payables@hooli.example"})
        _play(eng, owner, "add_item",
              {"name": "Copper Wire", "price": "28.00", "unit": "each", "kind": "service"})
        _, created = _play(eng, owner, "create_estimate",
                           {"customer": "Hooli",
                            "items": [{"item": "Copper Wire", "quantity": "1"}]})
        refused = _refuse(eng, owner, "email_estimate", {"estimate": created["data"]["number"]})
        assert refused["code"] == "email_not_set_up"
    finally:
        drop_everything(eng)
        eng.dispose()
