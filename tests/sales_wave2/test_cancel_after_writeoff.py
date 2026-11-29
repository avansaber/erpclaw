"""Cancelling an invoice while a part write-off stands is refused.

A part write-off leaves the invoice open with a write-off row standing. As with
a standing payment, credit note or discount, `cancel_invoice` refuses with its
own code instead of building a card: directly (the commit would otherwise hit
the invoice trigger's status transition with a database error) and after the
rest was paid and the payment reversed (the commit would otherwise strand a
phantom credit).
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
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


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright
    Dental, Cleaning at 90.00 and Filling at 100.00 (services). Today is
    2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _writeoffs(eng, inv_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.writeoff).where(
            t.writeoff.c.invoice_id == inv_id)).mappings()]


def _make_500(eng, owner, monkeypatch):
    """A submitted 500.00 invoice for Bright Dental: 5 x Filling at 100.00."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    return invoice["data"]["number"]


def test_cancel_after_a_part_writeoff_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("450.00"), "partly_paid")
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number})
    assert refused["code"] == "has_writeoffs", refused
    assert number in refused["text"] and "can't be cancelled" in refused["text"], refused["text"]
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("450.00"), "partly_paid")
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]


def test_cancel_after_a_part_writeoff_and_a_reversed_payment_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "450.00", "invoice": number},
                    monkeypatch)
    assert _invoice(eng, number)["status"] == "paid"
    _play(eng, owner, "reverse_payment", {"payment": paid["data"]["number"]}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("450.00")
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number})
    assert refused["code"] == "has_writeoffs", refused
    assert number in refused["text"] and "can't be cancelled" in refused["text"], refused["text"]
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("450.00") and inv["status"] != "cancelled"
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]
