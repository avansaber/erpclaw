"""A draft invoice is never emailed.

create_invoice with submit false and email true shows the draft line on its
card (no "Email to") and queues nothing; email_invoice refuses a draft
(invoice_is_draft, next action submit_invoice) and a cancelled invoice
(invoice_cancelled). A submitted invoice emails as today.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m

from conftest import drop_everything, empty_books

COMPANY = "Stark Manufacturing"
CUSTOMER = "Acme Corporation"
TO = "ap@acme.example"
ITEM = "Copper Wire"
DAY = "2026-11-15"
DRAFT_LINE = "A draft is not emailed. Submit it, then email it."


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _make_books(monkeypatch):
    """Made-up books with mail fully set up: Stark Manufacturing in USD, Acme
    Corporation with ap@acme.example, Copper Wire at 28.00 (a service, so the
    invoice needs no stock), the email plugin on with a sender. Today is
    2026-11-15. A submitted invoice with email true would show "Email to"."""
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
    _play(eng, owner, "switch_on_plugin", {"plugin": "email"}, monkeypatch, "2025-01-01")
    _play(eng, owner, "update_email_sender",
          {"from_address": "books@stark.example", "display_name": "Stark Books",
           "smtp_host": "smtp.example", "port": 587, "security": "starttls",
           "username": "books", "reply_to": "reply@stark.example"},
          monkeypatch, "2025-01-01")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    assert door.books_marked(eng) is True
    return eng, owner


@pytest.fixture
def books(monkeypatch):
    eng, owner = _make_books(monkeypatch)
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _draft_fields(**over):
    fields = {"customer": CUSTOMER,
              "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}],
              "submit": False, "email": True}
    fields.update(over)
    return fields


def _submitted_fields():
    return {"customer": CUSTOMER,
            "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}]}


def _rows_by_label(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row)
    return out


def _outbox_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(m.outbox.c.created_at)).mappings()]


def test_draft_with_email_cards_draft_line_and_queues_nothing(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "create_invoice", _draft_fields(), owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Save a draft sales invoice"
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["Email"]] == [DRAFT_LINE]
    assert "Email to" not in rows
    assert "Email subject" not in rows
    assert "Email body" not in rows

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "queued" not in posted["text"]
    assert _outbox_rows(eng) == []
    number = posted["data"]["number"]

    # Submit it, then email it: the draft submits and emails as today.
    _, submitted = _play(eng, owner, "submit_invoice", {"invoice": number}, monkeypatch)
    assert submitted["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["text"] == f"Queued invoice {number} to {TO}."
    assert len(_outbox_rows(eng)) == 1


def test_email_invoice_refuses_draft(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", _draft_fields(email=False), monkeypatch)
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    refused = door.act(eng, "email_invoice", {"invoice": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "invoice_is_draft"
    assert refused["text"] == f"{number} is a draft. Submit it, then email it."
    assert refused["next_action"] == "submit_invoice"
    assert _outbox_rows(eng) == []


def test_email_invoice_refuses_cancelled(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", _submitted_fields(), monkeypatch)
    number = posted["data"]["number"]
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    refused = door.act(eng, "email_invoice", {"invoice": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "invoice_cancelled"
    assert _outbox_rows(eng) == []


def test_email_invoice_submitted_still_cards_and_queues(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", _submitted_fields(), monkeypatch)
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["To"]] == [TO]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["text"] == f"Queued invoice {number} to {TO}."
    queued = _outbox_rows(eng)
    assert len(queued) == 1
    assert queued[0]["recipient"] == TO
    assert queued[0]["from_address"] == "books@stark.example"


def test_converted_draft_is_refused_email(books, monkeypatch):
    eng, owner = books
    _, created = _play(eng, owner, "create_estimate",
                       {"customer": CUSTOMER, "items": [{"item": ITEM, "quantity": "2"}]},
                       monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(eng, "convert_estimate",
                    {"estimate": created["data"]["number"], "submit": False}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _outbox_rows(eng) == []
    refused = door.act(eng, "email_invoice", {"invoice": posted["data"]["number"]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "invoice_is_draft"
    assert refused["next_action"] == "submit_invoice"
    assert _outbox_rows(eng) == []
