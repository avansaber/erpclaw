"""The reservation and landed-cost declarations join the stock manifest.

The series take numbers through the engine's numbering, and the landed-cost posting type reads as a
protected type naming its undo.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from conftest import file_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))

import stock_fixtures as sf
import pytest

import erpclaw_stock as stock
from erpclaw_core.module_registry import join_modules
from erpclaw_core.numbering import next_number

CASE = {"name": "reserve landed declarations", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
    "items": {"@item:wire": {"method": "moving_average"}},
    "default_warehouse": "@wh:main",
}, "before": []}


@pytest.fixture
def books(engine):
    engine = file_books(engine)
    return sf.Books(engine, CASE)


def test_module_declares_series_voucher_and_posting_type():
    found = join_modules("erpclaw_stock")
    assert found.declares["series"] == ["CP", "RSV", "LC", "LOT", "MV", "REQ"]
    assert found.declares["voucher_types"] == ["stock_landed_cost", "stock_landed_cost_moved", "stock_move"]
    assert list(found.declares["posting_types"]) == ["stock_landed_cost", "stock_landed_cost_moved", "stock_move"]


def test_manifest_carries_the_declarations():
    assert stock.MANIFEST.series == ["SC", "GR", "OS", "SW", "CP", "RSV", "LC", "LOT", "MV", "REQ"]
    assert "stock_landed_cost" in stock.MANIFEST.voucher_types
    posting = stock.MANIFEST.posting_types["stock_landed_cost"]
    assert (posting.moves, posting.label, posting.undo, posting.undo_action) == (
        "protected", "a landed cost", "reverse the landed cost", "reverse_landed_cost")
    for name in ("stock_reservation", "stock_reservation_use", "stock_reservation_release",
                 "stock_landed_cost", "stock_landed_cost_line"):
        assert name in stock.MANIFEST.owned_tables


def test_both_series_take_numbers(books):
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        assert next_number(ctx, "RSV", date(2026, 5, 4)) == "RSV-2026-00001"
        assert next_number(ctx, "RSV", date(2026, 5, 4)) == "RSV-2026-00002"
        assert next_number(ctx, "LC", date(2026, 5, 4)) == "LC-2026-00001"
