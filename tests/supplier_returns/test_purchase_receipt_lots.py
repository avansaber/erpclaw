"""A purchase receipt read names the lot and the expiry day of each line that has one, through the door."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
LOT_ITEMS = ("Plum Jam", "Fig Jam", "Honey")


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
        for name in LOT_ITEMS:
            _posted(eng, owner, "add_item", {"name": name, "unit": "each", "price": "2.40", "kind": "stock",
                                             "valuation_method": "fifo", "lot_tracked": True,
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
    return out


def _receive(eng, owner):
    order = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Plum Jam", "quantity": "10", "rate": "2.00"},
                  {"item": "Fig Jam", "quantity": "6", "rate": "3.00"},
                  {"item": "Circuit Board", "quantity": "4", "rate": "30.00"},
                  {"item": "Honey", "quantity": "5", "rate": "4.00"}]})["data"]["number"]
    out = _posted(eng, owner, "receive_purchase_order", {
        "order": order,
        "lines": [{"item": "Plum Jam", "received": "10", "lot": "PJ-4410", "expiry": "2031-07-09"},
                  {"item": "Fig Jam", "received": "6", "lot": "FJ-0071"},
                  {"item": "Circuit Board", "received": "4"},
                  {"item": "Honey", "received": "5", "rejected": "5", "reason": "all spoiled"}]})
    return out["data"]["number"]


def _lines(read):
    assert read["kind"] == "read", read
    return read["data"]["lines"]


def test_a_purchase_receipt_names_the_lot_and_expiry_of_each_line(books):
    eng, owner = books
    receipt = _receive(eng, owner)
    read = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    lines = _lines(read)
    assert [(ln["item"], ln.get("lot"), ln.get("expiry")) for ln in lines] == [
        ("Plum Jam", "PJ-4410", "2031-07-09"), ("Fig Jam", "FJ-0071", None),
        ("Circuit Board", None, None), ("Honey", None, None)]
    rows = [row for row in read["text"].splitlines() if row.startswith("  Line")]
    assert rows[0].endswith(", lot PJ-4410, expires 9 Jul 2031")
    assert rows[1].endswith(", lot FJ-0071")
    assert "lot" not in rows[2]
    assert "lot" not in rows[3] and "accepted 0" in rows[3]
    # The lines keep their other figures, and the amounts stand in the order of the text.
    assert [ln["accepted"] for ln in lines] == ["10", "6", "4", "0"]
    assert [(a["what"], a.get("of")) for a in read["amounts"]] == [
        ("total", None), ("line_value", "1"), ("line_value", "2"), ("line_value", "3"), ("line_value", "4")]


def test_a_cancelled_receipt_still_names_its_lots(books):
    eng, owner = books
    receipt = _receive(eng, owner)
    _posted(eng, owner, "cancel_purchase_receipt", {"receipt": receipt})
    read = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert read["data"]["status"] == "cancelled", read["data"]
    assert [(ln["item"], ln.get("lot"), ln.get("expiry")) for ln in _lines(read)] == [
        ("Plum Jam", "PJ-4410", "2031-07-09"), ("Fig Jam", "FJ-0071", None),
        ("Circuit Board", None, None), ("Honey", None, None)]


def test_a_receipt_with_no_lot_is_read_as_before(books):
    eng, owner = books
    order = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Circuit Board", "quantity": "4", "rate": "30.00"}]})["data"]["number"]
    receipt = _posted(eng, owner, "receive_purchase_order", {
        "order": order, "lines": [{"item": "Circuit Board", "received": "4"}]})["data"]["number"]
    read = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert _lines(read) == [{"line": 1, "item": "Circuit Board", "received": "4", "accepted": "4",
                             "rejected": "0", "rate": "30.00", "value": "120.00", "reason": None,
                             "returned": "0"}]


def test_with_the_stock_app_off_the_lines_are_as_before(books, monkeypatch):
    from erpclaw_core.common import Refusal
    from erpclaw_purchases import receipt_reads

    eng, owner = books
    receipt = _receive(eng, owner)
    real = receipt_reads.call_service

    def off(ctx, caller, name, payload):
        if name == "stock.entry_marks":
            raise Refusal("The stock app is not enabled in these books.", "plugin_not_enabled", plugin="stock")
        return real(ctx, caller, name, payload)

    monkeypatch.setattr(receipt_reads, "call_service", off)
    read = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert all("lot" not in ln and "expiry" not in ln for ln in _lines(read))
    assert [ln["accepted"] for ln in _lines(read)] == ["10", "6", "4", "0"]
