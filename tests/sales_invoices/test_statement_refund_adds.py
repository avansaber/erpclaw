"""A refund adds on the customer statement, matching the ledger.

A refund posts Dr 1200 with the customer as party, so it raises what the
customer owes. The statement must add refunds in the opening, the row and
the closing, like invoices; payments, credit notes and write-offs subtract.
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


def _setup_invoice_overpayment_refund_writeoff(eng, owner, monkeypatch):
    """One customer with an invoice, an overpayment, a refund and a write-off.
    Returns (written_number, billed_number, over_number, refund_number)."""
    # February invoice 500.00: 5 x Filling at 100.00.
    _play(eng, owner, "create_invoice",
          {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "5"}]},
          monkeypatch, "2026-02-10")
    # A 300.00 invoice written off in full.
    _, written = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "3"}]},
                       monkeypatch, "2026-03-05")
    written_number = written["data"]["number"]
    _play(eng, owner, "write_off_invoice", {"invoice": written_number, "date": "2026-03-06"},
          monkeypatch, "2026-03-06")
    # A 200.00 invoice paid 300.00, then 90.00 refunded.
    _, billed = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Filling", "quantity": "2"}]},
                      monkeypatch, "2026-03-10")
    billed_number = billed["data"]["number"]
    _, over = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "300.00",
                     "invoice": billed_number, "date": "2026-03-11"},
                    monkeypatch, "2026-03-11")
    over_number = over["data"]["number"]
    _, refunded = _play(eng, owner, "refund_customer",
                        {"customer": "Bright Dental", "amount": "90.00", "date": "2026-03-12"},
                        monkeypatch, "2026-03-12")
    refund_number = refunded["data"]["number"]
    return written_number, billed_number, over_number, refund_number


def test_statement_closing_equals_ledger_with_refund_and_writeoff(books, monkeypatch):
    eng, owner = books
    _, _, _, refund_number = _setup_invoice_overpayment_refund_writeoff(eng, owner, monkeypatch)
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-01-01", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    # Invoices 1000.00, paid 300.00, refund 90.00 adds, write-off 300.00
    # subtracts: 0 + 1000 - 300 + 90 - 300 = 490.00.
    assert data["closing"] == "490.00", data
    assert data["opening"] == "0.00", data
    by_number = {}
    for r in data["rows"]:
        by_number.setdefault(r["number"], []).append(r["amount"])
    assert by_number[refund_number] == ["90.00"], data["rows"]
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 31))
    assert Decimal(data["closing"]) == balance, (data["closing"], balance)


def test_statement_opening_equals_ledger_after_some_items(books, monkeypatch):
    eng, owner = books
    _setup_invoice_overpayment_refund_writeoff(eng, owner, monkeypatch)
    # From after the February invoice and the March write-off, but before the
    # March invoice, overpayment and refund.
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-07", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    data = out["data"]
    # Opening: invoices 800.00 before the 7th minus the 300.00 write-off.
    assert data["opening"] == "500.00", data
    balance = _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 6))
    assert Decimal(data["opening"]) == balance, (data["opening"], balance)
    # Closing still matches the ledger at the to date.
    assert Decimal(data["closing"]) == _ledger_balance_1200(eng, "Bright Dental", date(2026, 3, 31)), data
