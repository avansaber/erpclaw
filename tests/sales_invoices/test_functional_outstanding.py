"""A discount, write-off or credit note cuts functional_outstanding too.

Review example: home invoice 500.00, after-submit discount 50.00. The stored
outstanding becomes 450.00 but functional_outstanding stays 500.00, and a
later payment in full leaves 50.00 on a paid invoice. Every write that lowers
outstanding lowers functional_outstanding by the same amount at the invoice's
rate, as record_payment does.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_sales import tables as t


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Functional Outstanding Co", "currency": "USD",
               "fiscal_year_start_month": 1, "date_order": "MDY",
               "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item", {"name": "Cleaning", "price": "100.00", "kind": "service"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _make_500(eng, owner, monkeypatch):
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "5"}]}, monkeypatch)
    return posted["data"]["number"]


def test_discount_cuts_functional_outstanding(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "apply_invoice_discount",
          {"invoice": number, "amount": "50.00"}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("450.00")
    assert inv["functional_outstanding"] == Decimal("450.00")
    assert inv["status"] == "partly_paid"
    _play(eng, owner, "record_payment",
          {"invoice": number, "amount": "450.00", "account": "1100"}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["status"] == "paid"
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")


def test_writeoff_cuts_functional_outstanding(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice",
          {"invoice": number, "amount": "50.00"}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("450.00")
    assert inv["functional_outstanding"] == Decimal("450.00")
    assert inv["status"] == "partly_paid"


def test_untaxed_credit_cuts_functional_outstanding(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "create_credit_note", {
        "invoice": number, "items": [{"item": "Cleaning", "quantity": "1"}]}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("400.00")
    assert inv["functional_outstanding"] == Decimal("400.00")


def test_taxed_credit_cuts_functional_outstanding(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "5", "taxes": ["VAT"]}]}, monkeypatch)
    number = posted["data"]["number"]
    assert _invoice(eng, number)["functional_outstanding"] == Decimal("600.00")
    _play(eng, owner, "create_credit_note", {
        "invoice": number, "items": [{"item": "Cleaning", "quantity": "1"}]}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("480.00")
    assert inv["functional_outstanding"] == Decimal("480.00")
