"""Gross profit counts sales returns and discounts given.

Untaxed credit notes debit 4130 Sales Returns and after-submit discounts debit
4120 Discounts Given, but the profit metric read only 4100 Sales: after either
one the profit stayed high, and a credit note that took stock back even pushed
it up (5100 fell while sales stood still). Sales is now the net credit on
4100, 4120 and 4130 together; the cost stays the net debit on 5100. A taxed
credit note debits 4100 itself, so it must lower the profit once, not twice.

Made-up books with the test mark, seeded through `door.act` only.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.db import EVAL_MARK, mark_demo
from erpclaw_core.plugins import load_plugins
from erpclaw_core.setup import create_own_books

from conftest import drop_everything, empty_books

OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}


def _fresh_books():
    load_plugins()
    engine = empty_books()
    create_own_books(engine)
    mark_demo(engine, EVAL_MARK)
    return engine


def _post(engine, owner, monkeypatch, action, fields, today):
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def service_books(monkeypatch):
    """Harbor Dental Supply: Bright Dental, Filling at 100.00 (service)."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _post(engine, owner, monkeypatch, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_customer", {"name": "Bright Dental"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_item",
              {"name": "Filling", "price": "100.00", "unit": "each", "kind": "service"},
              "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine, owner
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def stock_books(monkeypatch):
    """Test Manufacturing: Initech, Gearbox Assembly at 124.00 on stock at 79.00 FIFO."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _post(engine, owner, monkeypatch, "set_up_company",
              {"name": "Test Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_customer", {"name": "Initech"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_item",
              {"name": "Gearbox Assembly", "price": "124.00", "unit": "each",
               "kind": "stock", "valuation_method": "fifo"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "record_opening_stock",
              {"lines": [{"item": "Gearbox Assembly", "warehouse": "Main Warehouse",
                           "quantity": "100", "rate": "79.00"}]}, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine, owner
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def bare_books(monkeypatch):
    """Set up, owing nothing and selling nothing."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _post(engine, owner, monkeypatch, "set_up_company",
              {"name": "Bare Books Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine, owner
    finally:
        drop_everything(engine)
        engine.dispose()


def _invoice(service_books, monkeypatch, quantity="5", day="2026-10-05", **extra):
    engine, owner = service_books
    posted = _post(engine, owner, monkeypatch, "create_invoice",
                   {"customer": "Bright Dental",
                    "items": [{"item": "Filling", "quantity": quantity, **extra}]}, day)
    return engine, owner, posted["data"]["number"]


def _profit(engine, owner):
    read = door.act(engine, "get_metric", {"metric": "profit", "period": dict(OCTOBER)}, owner)
    assert read["kind"] == "read", read
    return read


def test_untaxed_credit_note_lowers_profit_by_its_amount(service_books, monkeypatch):
    engine, owner, number = _invoice(service_books, monkeypatch)
    _post(engine, owner, monkeypatch, "create_credit_note",
          {"invoice": number, "items": [{"item": "Filling", "quantity": "2"}]}, "2026-10-12")
    read = _profit(engine, owner)
    assert read["data"]["value"] == "300.00", read
    assert read["data"]["rows"] == [{"name": "Sales", "value": "300.00"},
                                    {"name": "Cost of goods sold", "value": "0.00"}], read


def test_discount_after_submit_lowers_profit_by_its_amount(service_books, monkeypatch):
    engine, owner, number = _invoice(service_books, monkeypatch)
    _post(engine, owner, monkeypatch, "apply_invoice_discount",
          {"invoice": number, "amount": "50.00"}, "2026-10-12")
    read = _profit(engine, owner)
    assert read["data"]["value"] == "450.00", read
    assert read["data"]["rows"] == [{"name": "Sales", "value": "450.00"},
                                    {"name": "Cost of goods sold", "value": "0.00"}], read


def test_taxed_credit_note_lowers_profit_once_not_twice(service_books, monkeypatch):
    engine, owner = service_books
    _post(engine, owner, monkeypatch, "add_tax_rate",
          {"name": "OH-ST-6", "kind": "sale", "rate": "6"}, "2025-01-01")
    posted = _post(engine, owner, monkeypatch, "create_invoice",
                   {"customer": "Bright Dental",
                    "items": [{"item": "Filling", "quantity": "5", "taxes": ["OH-ST-6"]}]},
                   "2026-10-05")
    number = posted["data"]["number"]
    _post(engine, owner, monkeypatch, "create_credit_note",
          {"invoice": number, "items": [{"item": "Filling", "quantity": "1"}]}, "2026-10-12")
    read = _profit(engine, owner)
    assert read["data"]["value"] == "400.00", read
    assert read["data"]["rows"] == [{"name": "Sales", "value": "400.00"},
                                    {"name": "Cost of goods sold", "value": "0.00"}], read


def test_credit_note_taking_stock_back_lowers_sales_and_cost(stock_books, monkeypatch):
    engine, owner = stock_books
    posted = _post(engine, owner, monkeypatch, "create_invoice",
                   {"customer": "Initech",
                    "items": [{"item": "Gearbox Assembly", "quantity": "25", "rate": "124.00"}]},
                   "2026-10-05")
    number = posted["data"]["number"]
    _post(engine, owner, monkeypatch, "create_credit_note",
          {"invoice": number, "items": [{"item": "Gearbox Assembly", "quantity": "5"}]},
          "2026-10-12")
    read = _profit(engine, owner)
    assert read["data"]["rows"] == [{"name": "Sales", "value": "2480.00"},
                                    {"name": "Cost of goods sold", "value": "1580.00"}], read
    assert read["data"]["value"] == "900.00", read


def test_period_with_no_sales_and_no_cost_is_no_data(bare_books):
    engine, owner = bare_books
    read = _profit(engine, owner)
    assert read["data"]["value"] is None, read
    assert read["data"]["rows"] == [], read
    assert read["amounts"] == [], read


def test_profit_text_names_returns_and_discounts_accounts(service_books, monkeypatch):
    engine, owner, _ = _invoice(service_books, monkeypatch)
    read = _profit(engine, owner)
    assert read["data"]["value"] == "500.00", read
    for account in ("4100", "4120", "4130"):
        assert account in read["text"], read["text"]
