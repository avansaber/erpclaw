"""Profit for a period, and how many supplier bills are unpaid, through the door.

Made-up books with the test mark, seeded through `door.act` only (set up,
add items, invoice, goods received). October 2026 holds four invoices of 25
Gearbox Assembly at 124.00 on stock that cost 79.00 FIFO, so profit is
4,500.00; one delivery is still owed, so the unpaid bill count is 1.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.db import EVAL_MARK, mark_demo
from erpclaw_core.plugins import load_plugins
from erpclaw_core.setup import create_own_books

from bookdiff import assert_changes, snapshot
from conftest import drop_everything, empty_books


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


def _set_up(engine, owner, monkeypatch):
    _post(engine, owner, monkeypatch, "set_up_company",
          {"name": "Test Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
           "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")


@pytest.fixture
def profit_books(monkeypatch):
    """Four October invoices of 25 Gearbox Assembly at 124.00, stock at 79.00 FIFO."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _set_up(engine, owner, monkeypatch)
        _post(engine, owner, monkeypatch, "add_customer", {"name": "Initech"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_item",
              {"name": "Gearbox Assembly", "price": "124.00", "unit": "each",
               "kind": "stock", "valuation_method": "fifo"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "record_opening_stock",
              {"lines": [{"item": "Gearbox Assembly", "warehouse": "Main Warehouse",
                           "quantity": "100", "rate": "79.00"}]}, "2025-01-01")
        for day in ("2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"):
            _post(engine, owner, monkeypatch, "create_invoice",
                  {"customer": "Initech",
                   "items": [{"item": "Gearbox Assembly", "quantity": "25", "rate": "124.00"}]},
                  day)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def supplier_books(monkeypatch):
    """One delivery still owed: 10 Circuit Board at 30.00 from Elm Bearing Foundry."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _set_up(engine, owner, monkeypatch)
        _post(engine, owner, monkeypatch, "add_item",
              {"name": "Circuit Board", "price": "45.00", "unit": "each",
               "kind": "stock", "valuation_method": "fifo"}, "2025-01-01")
        _post(engine, owner, monkeypatch, "add_supplier", {"name": "Elm Bearing Foundry"},
              "2026-11-13")
        _post(engine, owner, monkeypatch, "record_goods_received",
              {"supplier": "Elm Bearing Foundry",
               "lines": [{"item": "Circuit Board", "quantity": "10", "rate": "30.00"}],
               "settlement": "still_owed"}, "2026-11-13")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def bare_books(monkeypatch):
    """Set up, owing nothing and selling nothing."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _set_up(engine, owner, monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


def _amounts(read):
    return {(a["what"], a["of"]): a["value"] for a in read["amounts"]}


def test_profit_last_month(profit_books):
    owner = door.person(profit_books)
    read = door.act(profit_books, "get_metric",
                    {"metric": "profit", "period": {"kind": "last_month"}}, owner)
    assert read["kind"] == "read"
    assert read["data"]["metric"] == "profit"
    assert read["data"]["value"] == "4500.00"
    assert read["data"]["unit"] == "money"
    assert read["data"]["from"] == "2026-10-01"
    assert read["data"]["to"] == "2026-10-31"
    assert read["data"]["rows"] == [{"name": "Sales", "value": "12400.00"},
                                    {"name": "Cost of goods sold", "value": "7900.00"}]
    amounts = _amounts(read)
    assert amounts[("value", None)] == "4500.00"
    assert amounts[("row", "Sales")] == "12400.00"
    assert amounts[("row", "Cost of goods sold")] == "7900.00"
    assert len(read["amounts"]) == 3


def test_profit_from_to(profit_books):
    owner = door.person(profit_books)
    read = door.act(profit_books, "get_metric",
                    {"metric": "profit",
                     "period": {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}},
                    owner)
    assert read["kind"] == "read"
    assert read["data"]["value"] == "4500.00"
    assert read["data"]["unit"] == "money"
    assert read["data"]["from"] == "2026-10-01"
    assert read["data"]["to"] == "2026-10-31"
    amounts = _amounts(read)
    assert amounts[("value", None)] == "4500.00"
    assert amounts[("row", "Sales")] == "12400.00"
    assert amounts[("row", "Cost of goods sold")] == "7900.00"


def test_unpaid_bill_count_with_one_open_delivery(supplier_books):
    owner = door.person(supplier_books)
    read = door.act(supplier_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    assert read["data"]["metric"] == "unpaid_bill_count"
    assert read["data"]["value"] == "1"
    assert read["data"]["unit"] == "count"
    assert read["data"]["to"] == "2026-11-15"
    assert read["data"]["rows"] == []
    assert read["amounts"] == []


def test_unpaid_bill_count_with_nothing_owed_is_no_data(bare_books):
    owner = door.person(bare_books)
    read = door.act(bare_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    assert read["data"]["metric"] == "unpaid_bill_count"
    assert read["data"]["value"] is None
    assert read["data"]["unit"] == "count"
    assert read["amounts"] == []
    assert "no data" in read["text"]


def test_profit_with_nothing_sold_is_no_data(bare_books):
    owner = door.person(bare_books)
    read = door.act(bare_books, "get_metric",
                    {"metric": "profit", "period": {"kind": "last_month"}}, owner)
    assert read["kind"] == "read"
    assert read["data"]["value"] is None
    assert read["data"]["rows"] == []
    assert read["amounts"] == []


def test_metric_reads_write_nothing(profit_books, supplier_books):
    for engine, fields in ((profit_books, {"metric": "profit", "period": {"kind": "last_month"}}),
                           (supplier_books, {"metric": "unpaid_bill_count"})):
        owner = door.person(engine)
        before = snapshot(engine)
        read = door.act(engine, "get_metric", fields, owner)
        assert read["kind"] == "read"
        assert_changes(before, snapshot(engine), {})
