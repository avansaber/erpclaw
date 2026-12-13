"""The sales read of what was paid on each invoice by two dates, in books money."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service

TODAY = "2026-11-15"
CUSTOMER = "Acme Corporation"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def paid_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Paid Read Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        _approve(eng, owner, "add_item", {"name": "Service", "price": "100.00"})
        yield eng, owner, monkeypatch
    finally:
        drop_everything(eng)
        eng.dispose()


def _call(eng, start, end):
    with eng.connect() as conn:
        return call_service(company_ctx(conn), "reports", "sales.paid_on_invoices",
                            {"start": start, "end": end})["rows"]


def _invoice(eng, owner, monkeypatch, day):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = _approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "10"}]})["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return out


def _pay(eng, owner, amount, day, invoice):
    return _approve(eng, owner, "record_payment", {
        "customer": CUSTOMER, "amount": amount, "date": day, "invoice": invoice})["data"]["number"]


def _paid_rows(rows):
    return [(r["invoice"], r["functional_total"], r["paid_before"], r["paid_by_end"], r["opening"]) for r in rows]


def test_paid_on_invoices_by_period(paid_books):
    eng, owner, monkeypatch = paid_books
    number = _invoice(eng, owner, monkeypatch, "2026-10-05")
    _pay(eng, owner, "400.00", "2026-10-20", number)
    _pay(eng, owner, "600.00", "2026-11-10", number)
    november = _call(eng, "2026-11-01", "2026-11-15")
    assert _paid_rows(november) == [(number, "1000.00", "400.00", "1000.00", False)]
    assert november[0]["invoice_id"]
    assert _paid_rows(_call(eng, "2026-10-01", "2026-10-31")) == [(number, "1000.00", "0.00", "400.00", False)]
    assert _call(eng, "2026-09-01", "2026-09-30") == []
    assert _call(eng, "2026-11-11", "2026-11-15") == []


def test_a_reversed_payment_lowers_the_paid_amount_on_its_own_date(paid_books):
    eng, owner, monkeypatch = paid_books
    number = _invoice(eng, owner, monkeypatch, "2026-10-05")
    payment = _pay(eng, owner, "1000.00", "2026-10-20", number)
    _approve(eng, owner, "reverse_payment", {"payment": payment, "date": "2026-11-03"})
    assert _paid_rows(_call(eng, "2026-11-01", "2026-11-15")) == [(number, "1000.00", "1000.00", "0.00", False)]
    assert _paid_rows(_call(eng, "2026-10-01", "2026-10-31")) == [(number, "1000.00", "0.00", "1000.00", False)]
    assert _call(eng, "2026-10-01", "2026-11-15") == []
