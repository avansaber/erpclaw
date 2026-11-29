"""The payment result counts a standing write-off when it says whether the invoice is paid.

The result of `record_payment` names each invoice it was applied to with its status just after the payment.
That status is the invoice total less every payment, credit note and discount posted up to the payment; a
write-off posted before the payment cuts the outstanding the same way, so it counts too. A write-off posted
after the payment does not change the payment's own text.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_sales import payment_by_key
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
    """Made-up books with the test mark: Harbor Dental Supply in USD, the customer Bright Dental and the
    service Filling at 100.00. Today is 2026-11-15."""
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
        _play(eng, owner, "add_item", {"name": "Filling", "price": "100.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _make_300(eng, owner, monkeypatch) -> str:
    """A submitted 300.00 invoice for Bright Dental: 3 x Filling at 100.00."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "3"}]}, monkeypatch)
    return invoice["data"]["number"]


def _status(eng, number) -> tuple[Decimal, str]:
    with eng.connect() as conn:
        inv = conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one()
    return inv["outstanding"], inv["status"]


def _read_back(eng, number) -> str:
    """The payment's text read back by its operation key, as the door answers a retried approval."""
    with eng.connect() as conn:
        key = conn.execute(select(t.payment.c.operation_key).where(t.payment.c.number == number)).scalar_one()
        return payment_by_key(company_ctx(conn), key).text


def test_payment_after_a_part_writeoff_says_paid(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "250.00", "invoice": number}, monkeypatch)
    assert _status(eng, number) == (Decimal("0.00"), "paid")
    assert f"Applied to {number} 250.00 USD (now paid)." in paid["text"], paid["text"]
    assert "(now paid)" in _read_back(eng, paid["data"]["number"])


def test_payment_short_of_the_rest_after_a_writeoff_says_partly_paid(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "200.00", "invoice": number}, monkeypatch)
    assert _status(eng, number) == (Decimal("50.00"), "partly_paid")
    assert f"Applied to {number} 200.00 USD (now partly paid)." in paid["text"], paid["text"]


def test_a_writeoff_after_the_payment_leaves_its_text(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "100.00", "invoice": number}, monkeypatch)
    assert f"Applied to {number} 100.00 USD (now partly paid)." in paid["text"], paid["text"]
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert _status(eng, number) == (Decimal("0.00"), "written_off")
    assert f"Applied to {number} 100.00 USD (now partly paid)." in _read_back(eng, paid["data"]["number"])
