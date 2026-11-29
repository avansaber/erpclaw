"""stock.csv: warehouses with their on-hand quantities and values."""
from __future__ import annotations

import csv
import io
import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Export Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _body(eng, owner, areas):
    read = door.act(eng, "export_books", {"areas": areas}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        return read, zf.read("stock.csv").decode("utf-8")


def test_empty_stock_exports_header_only(books):
    eng, owner = books
    read, body = _body(eng, owner, ["stock"])
    assert read["data"]["files"] == [{"name": "stock.csv", "rows": 0}]
    assert list(csv.reader(io.StringIO(body))) == [["warehouse", "item", "quantity", "value"]]


def test_stock_on_hand_exports_quantity_and_value(books):
    eng, owner = books
    _post(eng, owner, "add_item", {"name": "Copper Wire", "price": "20.00", "kind": "stock",
                                   "valuation_method": "fifo"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "5", "rate": "12.00"}]})
    read, body = _body(eng, owner, ["stock"])
    assert read["data"]["files"] == [{"name": "stock.csv", "rows": 1}]
    assert list(csv.reader(io.StringIO(body))) == [
        ["warehouse", "item", "quantity", "value"],
        ["Main Warehouse", "Copper Wire", "5", "60.00"]]
