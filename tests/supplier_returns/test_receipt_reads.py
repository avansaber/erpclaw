"""The receipt reads through the door, on fresh made-up books: one read across both receipt tables."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Circuit Board"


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
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "30.00",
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


def _order(eng, owner):
    _, out = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}]})
    return out["data"]["number"]


def _amounts(read):
    return [(a["what"], a.get("of"), a["value"]) for a in read["amounts"]]


def test_get_purchase_receipt_shows_rejects(books):
    eng, owner = books
    order = _order(eng, owner)
    _, out = _posted(eng, owner, "receive_purchase_order", {
        "order": order,
        "lines": [{"item": ITEM, "received": "10", "rejected": "2", "reason": "2 cracked"}]})
    receipt = out["data"]["number"]
    read = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["number"] == receipt
    assert read["data"]["kind"] == "purchase_receipt"
    assert read["data"]["order"] == order
    assert read["data"]["supplier"] == SUPPLIER
    assert read["data"]["date"] == TODAY
    assert read["data"]["total"] == "240.00"
    assert read["data"]["status"] == "open"
    assert read["data"]["lines"] == [{"line": 1, "item": ITEM, "received": "10", "accepted": "8",
                                      "rejected": "2", "rate": "30.00", "value": "240.00",
                                      "reason": "2 cracked", "returned": "0"}]
    assert ("total", None, "240.00") in _amounts(read)
    assert ("line_value", "1", "240.00") in _amounts(read)


def test_get_orderless_receipt_has_no_returned_key(books):
    eng, owner = books
    _, out = _posted(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "settlement": "still_owed",
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}]})
    number = out["data"]["number"]
    read = door.act(eng, "get_goods_receipt", {"receipt": number}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["number"] == number
    assert read["data"]["kind"] == "goods_received"
    assert read["data"]["order"] is None
    assert read["data"]["supplier"] == SUPPLIER
    assert read["data"]["total"] == "300.00"
    assert read["data"]["status"] == "open"
    assert read["data"]["lines"] == [{"line": 1, "item": ITEM, "received": "10", "accepted": "10",
                                      "rejected": "0", "rate": "30.00", "value": "300.00",
                                      "reason": None}]
    assert ("total", None, "300.00") in _amounts(read)


def test_get_unknown_receipt_refused(books):
    eng, owner = books
    out = door.act(eng, "get_goods_receipt", {"receipt": "PRN-2026-00999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "receipt_unknown"
    out = door.act(eng, "get_goods_receipt", {"receipt": "GR-2026-00999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "receipt_unknown"


def test_list_goods_receipts_merges_both_kinds_newest_first(books):
    eng, owner = books
    order = _order(eng, owner)
    _, received = _posted(eng, owner, "receive_purchase_order", {
        "order": order, "lines": [{"item": ITEM, "received": "10"}]})
    _, delivered = _posted(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "settlement": "still_owed",
        "lines": [{"item": ITEM, "quantity": "5", "rate": "30.00"}]})
    read = door.act(eng, "list_goods_receipts", {}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["count"] == 2
    assert [r["number"] for r in read["data"]["rows"]] == [received["data"]["number"],
                                                           delivered["data"]["number"]]
    assert [r["kind"] for r in read["data"]["rows"]] == ["purchase_receipt", "goods_received"]
    assert ("total", received["data"]["number"], "300.00") in _amounts(read)
    assert ("total", delivered["data"]["number"], "150.00") in _amounts(read)
    by_order = door.act(eng, "list_goods_receipts", {"order": order}, owner)
    assert [r["number"] for r in by_order["data"]["rows"]] == [received["data"]["number"]]
    by_supplier = door.act(eng, "list_goods_receipts", {"supplier": SUPPLIER}, owner)
    assert by_supplier["data"]["count"] == 2


def test_list_supplier_returns_sums_and_names_each(books):
    eng, owner = books
    order = _order(eng, owner)
    _, received = _posted(eng, owner, "receive_purchase_order", {
        "order": order, "lines": [{"item": ITEM, "received": "10"}]})
    receipt = received["data"]["number"]
    _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "2", "reason": "failed testing"}]})
    read = door.act(eng, "list_supplier_returns", {}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["count"] == 1
    assert read["data"]["rows"] == [{"number": "RTN-2026-00001", "receipt": receipt,
                                     "supplier": SUPPLIER, "date": TODAY, "total": "60.00"}]
    assert ("total", None, "60.00") in _amounts(read)
    assert ("total", "RTN-2026-00001", "60.00") in _amounts(read)
    by_receipt = door.act(eng, "list_supplier_returns", {"receipt": receipt}, owner)
    assert by_receipt["data"]["count"] == 1
    by_supplier = door.act(eng, "list_supplier_returns", {"supplier": SUPPLIER}, owner)
    assert by_supplier["data"]["count"] == 1


def test_list_supplier_returns_empty_names_none(books):
    eng, owner = books
    read = door.act(eng, "list_supplier_returns", {}, owner)
    assert read["kind"] == "read", read
    assert read["data"] == {"count": 0, "rows": []}


def test_tools_sit_in_the_purchase_orders_area():
    """Each tool of the two new modules declares the purchase orders area, read from the declarations."""
    from erpclaw_purchases import receipt_reads, returns

    for module in (receipt_reads, returns):
        assert module.DECLARES, module.__name__
        for name, place in module.DECLARES["tool_areas"].items():
            assert place.area == "purchase_orders", name
