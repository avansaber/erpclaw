"""The customer statement counts discounts after submit and hand opening items.

A discount granted after submit posts Discounts Given against the receivable
and lowers the invoice's outstanding, not its total; a hand opening item posts
a receivable line dated on the books' start. The statement must count both,
so its closing matches the customer's balance on account 1200.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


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


def _ledger_balance_1200(eng, customer: str, as_of: date) -> Decimal:
    """The customer's balance on account 1200 in the ledger: debit minus
    credit on postings dated on or before as_of."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(select(le.c.functional_debit, le.c.functional_credit)
                            .join(p, p.c.id == le.c.posting_id)
                            .join(a, a.c.id == le.c.account_id)
                            .join(party, party.c.id == le.c.party_id)
                            .where(le.c.company_id == ctx.company_id,
                                   a.c.number == "1200",
                                   party.c.name == customer,
                                   p.c.posting_date <= as_of)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), Decimal("0"))


def _setup_discount_paid(eng, owner, monkeypatch):
    """A 100.00 invoice discounted 10.00 after submit, then paid 90.00.
    Returns (invoice_number, payment_number)."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "1"}]},
                       monkeypatch, "2026-03-02")
    number = invoice["data"]["number"]
    _play(eng, owner, "apply_invoice_discount",
          {"invoice": number, "amount": "10.00", "date": "2026-03-03"},
          monkeypatch, "2026-03-03")
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "90.00",
                     "invoice": number, "date": "2026-03-04"},
                    monkeypatch, "2026-03-04")
    return number, paid["data"]["number"]


def _setup_hand_opening_paid(eng, owner, monkeypatch, old_reference="OLD-1"):
    """A 200.00 hand opening item, then a 200.00 payment with no invoice named.
    Returns (opening_number, payment_number)."""
    line = {"customer": "Bright Dental", "amount": "200.00"}
    if old_reference is not None:
        line["old_reference"] = old_reference
    _, opening = _play(eng, owner, "record_opening_position",
                       {"customer_lines": [line]},
                       monkeypatch, "2026-03-01")
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "200.00", "date": "2026-03-10"},
                    monkeypatch, "2026-03-10")
    return opening["data"]["number"], paid["data"]["number"]


def test_discount_after_submit_closes_at_zero(books, monkeypatch):
    eng, owner = books
    number, pay_number = _setup_discount_paid(eng, owner, monkeypatch)
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-01", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    assert (data["opening"], data["invoiced"], data["paid"], data["discounts"],
            data["closing"]) == ("0.00", "100.00", "90.00", "10.00", "0.00"), data
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2026-03-02", number, "100.00"), ("2026-03-03", number, "-10.00"),
        ("2026-03-04", pay_number, "-90.00")], data["rows"]
    assert "Invoiced 100.00, paid 90.00, discounts 10.00, closing 0.00 USD." in out["text"], out["text"]
    assert [(a["what"], a["of"], a["value"]) for a in out["amounts"]] == [
        ("amount", "opening", "0.00"), ("row", number, "100.00"),
        ("row", number, "-10.00"), ("row", pay_number, "-90.00"),
        ("amount", "invoiced", "100.00"), ("amount", "paid", "90.00"),
        ("amount", "discounts", "10.00"), ("total", "Bright Dental", "0.00")]
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 31))
    assert Decimal(data["closing"]) == balance, (data["closing"], balance)


def test_discount_before_the_from_date_is_in_the_opening(books, monkeypatch):
    eng, owner = books
    _, pay_number = _setup_discount_paid(eng, owner, monkeypatch)
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-04", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    assert data["opening"] == "90.00", data
    assert "discounts" not in data, data
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2026-03-04", pay_number, "-90.00")], data["rows"]
    assert data["closing"] == "0.00", data
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 3))
    assert Decimal(data["opening"]) == balance, (data["opening"], balance)
    assert Decimal(data["closing"]) == _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 31)), data


def test_hand_opening_then_payment_closes_at_zero(books, monkeypatch):
    eng, owner = books
    _, pay_number = _setup_hand_opening_paid(eng, owner, monkeypatch)
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-01", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    assert data["opening"] == "200.00", data
    assert data["paid"] == "200.00", data
    assert data["closing"] == "0.00", data
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2026-03-10", pay_number, "-200.00")], data["rows"]
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 2, 28))
    assert Decimal(data["opening"]) == balance, (data["opening"], balance)
    assert Decimal(data["closing"]) == _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 31)), data


def test_hand_opening_is_a_row_with_its_old_reference(books, monkeypatch):
    eng, owner = books
    _, pay_number = _setup_hand_opening_paid(eng, owner, monkeypatch)
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "to": "2026-03-31", "include_paid": True},
                monkeypatch, "2026-11-15")
    data = out["data"]
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2025-01-01", "OLD-1", "200.00"), ("2026-03-10", pay_number, "-200.00")], data["rows"]
    assert (data["opening"], data["invoiced"], data["paid"], data["closing"]) == (
        "0.00", "200.00", "200.00", "0.00"), data


def test_an_open_hand_opening_sets_the_first_date(books, monkeypatch):
    eng, owner = books
    _, opening = _play(eng, owner, "record_opening_position",
                       {"customer_lines": [{"customer": "Bright Dental", "amount": "200.00"}]},
                       monkeypatch, "2026-03-01")
    op_number = opening["data"]["number"]
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2025-01-01", op_number, "200.00")], data["rows"]
    assert data["closing"] == "200.00", data
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 11, 15))
    assert Decimal(data["closing"]) == balance, (data["closing"], balance)
