"""Lot and serial refusals on items the books do not track that way, through the
door and through the books server's tool call."""
from __future__ import annotations

import pytest

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def test_lot_on_an_untracked_item_is_refused(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Widget", price="12.00")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE,
                                    "lines": [{"item": "Widget", "quantity": "1", "rate": "12.00",
                                               "lot": "W-1"}]})
    assert out["code"] == "lot_not_tracked", out
    assert out["field"] == "lines.0.lot", out
    assert "Widget" in out["text"] and "W-1" in out["text"], out


def test_expiry_without_a_lot_on_an_untracked_item_is_refused(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Widget", price="12.00")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE,
                                    "lines": [{"item": "Widget", "quantity": "1", "rate": "12.00",
                                               "expiry": "2027-06-30"}]})
    assert out["code"] == "lot_not_tracked", out
    assert out["field"] == "lines.0.expiry", out


def test_serial_on_an_untracked_item_is_refused(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Widget", price="12.00")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE,
                                    "lines": [{"item": "Widget", "quantity": "1", "rate": "12.00",
                                               "serial": "S-1"}]})
    assert out["code"] == "serial_not_tracked", out
    assert out["field"] == "lines.0.serial", out
    assert "Widget" in out["text"] and "S-1" in out["text"], out


def test_range_on_an_untracked_item_names_the_range_field(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Widget", price="12.00")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE,
                                    "lines": [{"item": "Widget", "quantity": "3", "rate": "12.00",
                                               "first_serial": "S-1", "serial_count": 3}]})
    assert out["code"] == "serial_not_tracked", out
    assert out["field"] == "lines.0.first_serial", out


def test_lot_refusal_through_the_server_tool(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Widget", price="12.00")
    out = books.mcp_refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                        "warehouse": books.WAREHOUSE,
                                        "lines": [{"item": "Widget", "quantity": "1", "rate": "12.00",
                                                   "lot": "W-1"}]}, "s-receipt-tracked")
    assert out["code"] == "lot_not_tracked", out
    assert out["field"] == "lines.0.lot", out
