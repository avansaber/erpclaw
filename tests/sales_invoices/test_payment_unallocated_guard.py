"""The database guards a payment's unallocated credit: it only goes down, never below zero.

Raw SQL here runs as the books' owner, below the engine's code: the payment
trigger is what refuses it. The only code that lowers unallocated after the
payment is recorded is a refund through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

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


def _invoice_180_paid_270(eng, owner, monkeypatch):
    """INV for 180.00 (2 x Cleaning) paid 270.00 by transfer; returns the payment number (90.00 credit)."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Cleaning", "quantity": "2"}]},
                       monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "270.00", "invoice": invoice["data"]["number"],
                     "method": "transfer"},
                    monkeypatch)
    return paid["data"]["number"]


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(t.payment.c.number == number)).mappings().one())


def _refused(eng, sql, params):
    """The raw UPDATE is refused by the database and leaves nothing behind."""
    with pytest.raises(DBAPIError, match="refused"):
        with eng.begin() as conn:
            conn.execute(text(sql), params)


@pytest.mark.postgres_only("database triggers")
def test_raising_unallocated_is_refused(books, monkeypatch):
    eng, owner = books
    number = _invoice_180_paid_270(eng, owner, monkeypatch)
    assert _payment(eng, number)["unallocated"] == Decimal("90.00")
    _refused(eng, "UPDATE sales_payment SET unallocated = '100.00' WHERE number = :n", {"n": number})
    assert _payment(eng, number)["unallocated"] == Decimal("90.00")
    # from nothing too: a fully consumed payment cannot gain credit either
    _play(eng, owner, "refund_customer",
          {"customer": "Bright Dental", "amount": "90.00"},
          monkeypatch)
    assert _payment(eng, number)["unallocated"] == Decimal("0.00")
    _refused(eng, "UPDATE sales_payment SET unallocated = '1.00' WHERE number = :n", {"n": number})
    assert _payment(eng, number)["unallocated"] == Decimal("0.00")


@pytest.mark.postgres_only("database triggers")
def test_setting_unallocated_below_zero_is_refused(books, monkeypatch):
    eng, owner = books
    number = _invoice_180_paid_270(eng, owner, monkeypatch)
    _refused(eng, "UPDATE sales_payment SET unallocated = '-1.00' WHERE number = :n", {"n": number})
    assert _payment(eng, number)["unallocated"] == Decimal("90.00")


def test_lowering_unallocated_within_zero_is_accepted(books, monkeypatch):
    eng, owner = books
    number = _invoice_180_paid_270(eng, owner, monkeypatch)
    with eng.begin() as conn:
        conn.execute(text("UPDATE sales_payment SET unallocated = '10.00' WHERE number = :n"), {"n": number})
    assert _payment(eng, number)["unallocated"] == Decimal("10.00")
    with eng.begin() as conn:  # all the way to zero is accepted too
        conn.execute(text("UPDATE sales_payment SET unallocated = '0.00' WHERE number = :n"), {"n": number})
    assert _payment(eng, number)["unallocated"] == Decimal("0.00")


def test_a_refund_through_the_door_still_lowers_unallocated(books, monkeypatch):
    eng, owner = books
    number = _invoice_180_paid_270(eng, owner, monkeypatch)
    _, posted = _play(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "60.00"},
                      monkeypatch)
    assert posted["data"]["amount"] == "60.00"
    assert _payment(eng, number)["unallocated"] == Decimal("30.00")


@pytest.mark.postgres_only("database triggers")
def test_the_other_payment_rules_still_hold(books, monkeypatch):
    eng, owner = books
    number = _invoice_180_paid_270(eng, owner, monkeypatch)
    _refused(eng, "UPDATE sales_payment SET amount = '1.00' WHERE number = :n", {"n": number})
    _refused(eng, "UPDATE sales_payment SET number = 'X' WHERE number = :n", {"n": number})
    with pytest.raises(DBAPIError, match="only once its posting is reversed"):
        with eng.begin() as conn:
            conn.execute(text("UPDATE sales_payment SET status = 'cancelled' WHERE number = :n"), {"n": number})
