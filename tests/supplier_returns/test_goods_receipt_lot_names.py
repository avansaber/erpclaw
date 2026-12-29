"""A goods receipt read names the lot and the expiry day of each line that has one, through the door."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Read Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": "Plum Jam", "unit": "each", "price": "2.40",
                                         "kind": "stock", "valuation_method": "fifo", "lot_tracked": True,
                                         "warehouse": "Main Warehouse"})
        _posted(eng, owner, "add_item", {"name": "Circuit Board", "unit": "each", "price": "30.00",
                                         "kind": "stock", "valuation_method": "fifo",
                                         "warehouse": "Main Warehouse"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


def test_a_receipt_with_two_lots_names_both(books):
    eng, owner = books
    _, out = _posted(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "settlement": "still_owed",
        "lines": [{"item": "Plum Jam", "quantity": "360", "rate": "2.00", "lot": "PJ-4410",
                   "expiry": "2031-07-09"},
                  {"item": "Plum Jam", "quantity": "120", "rate": "2.00", "lot": "PJ-4411"},
                  {"item": "Circuit Board", "quantity": "4", "rate": "30.00"}]})
    read = door.act(eng, "get_goods_receipt", {"receipt": out["data"]["number"]}, owner)
    assert read["kind"] == "read", read
    rows = [line for line in read["text"].splitlines() if line.startswith("  Line")]
    assert rows[0].endswith(", lot PJ-4410, expires 9 Jul 2031")
    assert rows[1].endswith(", lot PJ-4411")
    assert "lot" not in rows[2]
    assert [(ln.get("lot"), ln.get("expiry")) for ln in read["data"]["lines"]] == [
        ("PJ-4410", "2031-07-09"), ("PJ-4411", None), (None, None)]
