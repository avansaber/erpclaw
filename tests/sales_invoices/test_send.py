"""Email an invoice to the customer, through the door on fresh made-up books.

The owner approves the exact message on a card; on approve the message is
queued in the outbox and the runner delivers it. Nothing is posted. The
folder connector counts as set up: with only it on, the message queues
without a sender and the runner writes the file.
"""
from __future__ import annotations

import os
from email import message_from_binary_file

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, outbox, setup
from erpclaw_core import models as m

from conftest import drop_everything, empty_books

COMPANY = "Stark Manufacturing"
CUSTOMER = "Acme Corporation"
TO = "ap@acme.example"
ITEM = "Copper Wire"
DAY = "2026-11-15"
DUE_LINE = "Due: 15 Dec 2026"


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _make_books(monkeypatch, folder: bool):
    """Made-up books with the test mark: Stark Manufacturing in USD, Acme
    Corporation with ap@acme.example, Copper Wire at 28.00 (a service, so the
    invoice needs no stock). With `folder`, the mail folder connector is
    switched on, as the email-ready seed does. Today is
    2026-11-15."""
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    _play(eng, owner, "set_up_company",
          {"name": COMPANY, "currency": "USD", "fiscal_year_start_month": 1,
           "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_customer", {"name": CUSTOMER, "email": TO}, monkeypatch, "2025-01-01")
    _play(eng, owner, "add_item",
          {"name": ITEM, "price": "28.00", "unit": "each", "kind": "service"},
          monkeypatch, "2025-01-01")
    if folder:
        _play(eng, owner, "switch_on_plugin", {"plugin": "email_folder"}, monkeypatch, "2025-01-01")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    assert door.books_marked(eng) is True
    return eng, owner


@pytest.fixture
def books(monkeypatch):
    eng, owner = _make_books(monkeypatch, folder=True)
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def books_no_mail(monkeypatch):
    """The same books with no mail connector switched on."""
    eng, owner = _make_books(monkeypatch, folder=False)
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _make_invoice(eng, owner, monkeypatch, customer=CUSTOMER):
    """A submitted 56.00 invoice: 2 x Copper Wire at sent rate 28.00."""
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": customer,
                       "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}]},
                      monkeypatch)
    return posted["data"]["number"]


def _rows_by_label(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row)
    return out


def _expected_body(number):
    return [f"Hello {CUSTOMER},", "", f"Please find invoice {number} below.", "",
            "  2 x Copper Wire @ 28.00 = 56.00", "", "Total: 56.00 USD", DUE_LINE, "",
            f"Thank you, {COMPANY}"]


def _outbox_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(m.outbox.c.created_at)).mappings()]


def _posting_ids(eng):
    with eng.connect() as conn:
        return set(conn.execute(select(m.posting.c.id)).scalars())


# --- 1. the worked example -----------------------------------------------------------------------

def test_email_invoice_cards_queues_and_posts_nothing(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    subject = f"Invoice {number} from {COMPANY}"
    expected = _expected_body(number)
    before = _posting_ids(eng)

    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Email an invoice"
    assert "business_date" not in card
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["To"]] == [TO]
    assert [r["value"] for r in rows["Email subject"]] == [subject]
    assert [r["value"] for r in rows["Email body"]] == expected
    assert [a for r in rows["Email body"] for a in r["amounts"]] == ["28.00", "56.00", "56.00"]
    assert [b["text"] for b in card["books"]] == ["Nothing is posted."]
    assert [b["amount"] for b in card["books"]] == [None]
    assert _posting_ids(eng) == before  # the card writes nothing

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == f"Queued invoice {number} to {TO}."
    assert posted["data"] == {"number": number, "to": TO}
    assert posted["amounts"] == []
    assert posted["ledger"] == []
    assert _posting_ids(eng) == before  # the approval posts nothing

    queued = _outbox_rows(eng)
    assert len(queued) == 1
    row = queued[0]
    assert row["slot"] == "send_message"
    assert row["recipient"] == TO
    assert row["subject"] == subject
    assert row["body"] == "\n".join(expected)
    assert row["status"] == "queued"  # queued, not yet sent, at approve time
    assert row["delivered_at"] is None
    assert row["from_address"] is None  # the folder books hold no sender

    outbox.deliver_pending(eng)  # the runner delivers it after approval
    names = os.listdir(os.environ["ERPCLAW_MAIL_DIR"])
    assert len(names) == 1
    with open(os.path.join(os.environ["ERPCLAW_MAIL_DIR"], names[0]), "rb") as handle:
        msg = message_from_binary_file(handle)
    assert TO in msg["To"]
    assert msg["Subject"] == subject


# --- 2. only invoices send -----------------------------------------------------------------------

def test_unknown_and_credit_note_numbers_are_refused(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "email_invoice", {"invoice": "INV-2026-00999"})
    assert refused["code"] == "invoice_unknown"

    _, credit = _play(eng, owner, "create_credit_note",
                      {"invoice": number, "everything": True}, monkeypatch)
    refused = _refuse(eng, owner, "email_invoice", {"invoice": credit["data"]["number"]})
    assert refused["code"] == "invoice_unknown"
    refused = _refuse(eng, owner, "email_invoice", {"invoice": "ST-2026-00001"})
    assert refused["code"] == "invoice_unknown"
    assert _outbox_rows(eng) == []


# --- 3. the address and the setup ----------------------------------------------------------------

def test_customer_without_email_is_refused(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Wayne Enterprises"}, monkeypatch, "2025-01-01")
    number = _make_invoice(eng, owner, monkeypatch, customer="Wayne Enterprises")
    refused = _refuse(eng, owner, "email_invoice", {"invoice": number})
    assert refused["code"] == "email_missing"
    assert refused["text"] == "Wayne Enterprises has no email address on file."
    assert refused["next_action"] == "change_customer"
    assert _outbox_rows(eng) == []


def test_missing_slot_is_refused(books_no_mail, monkeypatch):
    eng, owner = books_no_mail
    number = _make_invoice(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "email_invoice", {"invoice": number})
    assert refused["code"] == "email_not_set_up"
    assert refused["text"] == "Email isn't set up."
    assert refused["next_action"] == "switch_on_plugin"
    assert _outbox_rows(eng) == []


def test_missing_sender_is_refused(books_no_mail, monkeypatch):
    eng, owner = books_no_mail
    _play(eng, owner, "switch_on_plugin", {"plugin": "email"}, monkeypatch, "2025-01-01")
    number = _make_invoice(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "email_invoice", {"invoice": number})
    assert refused["code"] == "email_not_set_up"
    assert refused["text"] == ("Email isn't set up: the email sender is not saved. "
                               "Only the owner can set up the email sender.")
    assert refused["next_action"] == "update_email_sender"
    assert _outbox_rows(eng) == []


# --- 4. direct send at creation ------------------------------------------------------------------

def test_create_invoice_email_is_no_longer_planned(books_no_mail, monkeypatch):
    import erpclaw_sales

    assert not hasattr(erpclaw_sales, "EMAIL_PLANNED")  # no switch holds creation email back
    eng, owner = books_no_mail
    _play(eng, owner, "switch_on_plugin", {"plugin": "email"}, monkeypatch, "2025-01-01")
    _play(eng, owner, "update_email_sender",
          {"from_address": "books@stark.example", "display_name": "Stark Books",
           "smtp_host": "smtp.example", "port": 587, "security": "starttls",
           "username": "books", "reply_to": "reply@stark.example"},
          monkeypatch, "2025-01-01")

    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "create_invoice",
                    {"customer": CUSTOMER,
                     "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}],
                     "email": True},
                    owner)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["Email to"]] == [TO]
    assert [r["value"] for r in rows["Email subject"]] == [f"Invoice [invoice number] from {COMPANY}"]
    assert [a for r in rows["Email body"] for a in r["amounts"]] == ["28.00", "56.00", "56.00"]

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    assert posted["text"].endswith(f"Email to {TO} queued.")
    queued = _outbox_rows(eng)
    assert len(queued) == 1
    assert queued[0]["recipient"] == TO
    assert queued[0]["subject"] == f"Invoice {number} from {COMPANY}"
    assert queued[0]["from_address"] == "books@stark.example"
