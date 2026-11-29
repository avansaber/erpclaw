"""unpaid_bill_count counts every open payable item of the kinds a bill can be.

The count took open `supplier_payable` rows with the
source `stock_goods_received` only, so submitted supplier bills and opening
supplier items were never counted. Made-up books with the test mark, seeded
through `door.act` only (set up, add suppliers, record and submit bills,
opening position, goods received).
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.db import EVAL_MARK, mark_demo
from erpclaw_core.plugins import load_plugins
from erpclaw_core.setup import create_own_books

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


def _bill_books(monkeypatch):
    """Two submitted bills from Steel Co (920.00, 300.00), one opening supplier
    item (150.00) and one delivery still owed: four open payable items."""
    engine = _fresh_books()
    owner = door.person(engine)
    _set_up(engine, owner, monkeypatch)
    _post(engine, owner, monkeypatch, "add_supplier", {"name": "Steel Co"}, "2026-11-09")
    _post(engine, owner, monkeypatch, "add_supplier", {"name": "Foundry Ltd"}, "2026-11-09")
    _post(engine, owner, monkeypatch, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "920.00"}],
           "date": "2026-11-10", "due_date": "2026-12-10", "submit": True}, "2026-11-10")
    _post(engine, owner, monkeypatch, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Rent", "amount": "300.00"}],
           "date": "2026-11-11", "due_date": "2026-12-11", "submit": True}, "2026-11-11")
    _post(engine, owner, monkeypatch, "record_opening_position",
          {"supplier_lines": [{"supplier": "Foundry Ltd", "amount": "150.00",
                               "old_reference": "Dec statement"}]}, "2026-11-12")
    _post(engine, owner, monkeypatch, "add_item",
          {"name": "Circuit Board", "price": "45.00", "unit": "each",
           "kind": "stock", "valuation_method": "fifo"}, "2026-11-12")
    _post(engine, owner, monkeypatch, "record_goods_received",
          {"supplier": "Steel Co",
           "lines": [{"item": "Circuit Board", "quantity": "10", "rate": "30.00"}],
           "settlement": "still_owed"}, "2026-11-13")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    return engine


@pytest.fixture
def billed_books(monkeypatch):
    engine = _bill_books(monkeypatch)
    try:
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.fixture
def bills_only_books(monkeypatch):
    """Two submitted bills and no goods receipts, the review's example."""
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _set_up(engine, owner, monkeypatch)
        _post(engine, owner, monkeypatch, "add_supplier", {"name": "Steel Co"}, "2026-11-09")
        _post(engine, owner, monkeypatch, "record_bill",
              {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "920.00"}],
               "date": "2026-11-10", "due_date": "2026-12-10", "submit": True}, "2026-11-10")
        _post(engine, owner, monkeypatch, "record_bill",
              {"supplier": "Steel Co", "lines": [{"account": "Rent", "amount": "300.00"}],
               "date": "2026-11-11", "due_date": "2026-12-11", "submit": True}, "2026-11-11")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield engine
    finally:
        drop_everything(engine)
        engine.dispose()


def test_unpaid_bill_count_counts_bills_opening_and_deliveries(billed_books):
    owner = door.person(billed_books)
    read = door.act(billed_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    assert read["data"]["metric"] == "unpaid_bill_count"
    assert read["data"]["value"] == "4"
    assert read["data"]["unit"] == "count"
    assert read["data"]["rows"] == []
    assert read["amounts"] == []


def test_unpaid_bill_count_with_bills_only_is_two(bills_only_books):
    owner = door.person(bills_only_books)
    read = door.act(bills_only_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    assert read["data"]["value"] == "2"
    assert read["data"]["unit"] == "count"


def test_unpaid_bill_count_leaves_out_a_paid_bill(billed_books, monkeypatch):
    owner = door.person(billed_books)
    _post(billed_books, owner, monkeypatch, "pay_supplier",
          {"supplier": "Steel Co", "amount": "920.00"}, "2026-11-15")
    read = door.act(billed_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    assert read["data"]["value"] == "3"


def test_unpaid_bill_count_words_say_what_it_counts(billed_books):
    owner = door.person(billed_books)
    read = door.act(billed_books, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read"
    text = read["text"].lower()
    assert "supplier bill" in text
    assert "deliver" in text
    assert "opening" in text
