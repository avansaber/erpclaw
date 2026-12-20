"""The database refuses to cancel an invoice while a write-off stands.

`cancel_invoice` holds this rule in code already (`has_writeoffs`); the
invoice trigger's cancel guard holds it since sales_0010. Raw SQL here runs as
the books' owner, below the engine's code: the write-off row is inserted
without the door, so the invoice stays submitted with its full outstanding and
the later raw cancel reaches the cancel guard with only the write-off stopping
it (its posting is reversed first, and no payment, credit note or discount
stands). The same raw cancel with nothing standing is accepted.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import db, door, ledger, setup
from erpclaw_core.common import company_ctx, new_id
from erpclaw_sales import tables as t
from erpclaw_sales.writeoff import BAD_DEBT_ACCOUNT

from conftest import drop_everything, empty_books

TODAY = date(2026, 11, 15)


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


def _stand_writeoff(eng, inv, amount):
    """A write-off row below the door: the invoice row itself is untouched, so
    it stays submitted with its full outstanding and only the write-off can
    stop the later raw cancel."""
    with eng.begin() as conn:
        conn.execute(t.writeoff.insert().values(
            id=new_id(), company_id=inv["company_id"], invoice_id=inv["id"], currency="USD",
            amount=amount, account=BAD_DEBT_ACCOUNT, reason=None, posting_date=TODAY,
            operation_key=new_id()))


def _reverse_invoice_posting(eng, inv_id):
    """A real mirror of the invoice's posting below the door, so the cancel
    guard's reversal check passes."""
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, "sales_invoice", inv_id)
        ledger.reverse(ctx, posting["id"], TODAY)


def _raw_cancel(eng, inv_id):
    with eng.begin() as conn:
        conn.execute(text("UPDATE sales_invoice SET status = 'cancelled', outstanding = '0.00' "
                          "WHERE id = :id"), {"id": inv_id})


@pytest.mark.postgres_only("database triggers")
def test_the_database_refuses_a_cancel_with_only_a_writeoff_standing(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("500.00"), "submitted")
    _stand_writeoff(eng, inv, Decimal("50.00"))
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("500.00"), "submitted")

    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number})
    assert refused["code"] == "has_writeoffs", refused
    assert number in refused["text"] and "can't be cancelled" in refused["text"], refused["text"]

    _reverse_invoice_posting(eng, inv["id"])
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("500.00"), "submitted")
    with pytest.raises(DBAPIError) as e:
        _raw_cancel(eng, inv["id"])
    assert "with no payment, credit note, discount or write-off standing" in str(e.value), str(e.value)
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("500.00"), "submitted")
    assert [r["amount"] for r in _writeoffs(eng, inv["id"])] == [Decimal("50.00")]


def test_a_raw_cancel_with_nothing_standing_is_accepted(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("500.00"), "submitted")
    _reverse_invoice_posting(eng, inv["id"])
    _raw_cancel(eng, inv["id"])
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("0.00"), "cancelled")
