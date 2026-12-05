"""The stock list by lot: one row for each lot held under the named number."""
from __future__ import annotations

from stock_view_helpers import (amount_rows, company, figures_in_order, make_item, make_supplier, make_warehouse,
                                read_list_stock, receive)

DAY = "2026-10-20"


def _receive_lot(engine, cid):
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "100", "rate": "5.00",
              "lot": "A-77", "expiry": "2027-06-30"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "50", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")


def test_lot_filter_shows_the_lot_row_with_no_total(engine):
    cid = company(engine)
    _receive_lot(engine, cid)
    out = read_list_stock(engine, cid, item="Glass Jar", lot="A-77")
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Glass Jar @ Main Warehouse lot A-77", "100"),
        ("reserved", "Glass Jar @ Main Warehouse lot A-77", "0"),
        ("available", "Glass Jar @ Main Warehouse lot A-77", "100"),
        ("value", "Glass Jar @ Main Warehouse lot A-77", "500.00")]
    assert out.text == ("Glass Jar @ Main Warehouse lot A-77: 100 each on hand, 0 reserved, 100 available, "
                        "500.00 USD")
    assert figures_in_order(out.text, out.amounts, "USD")


def test_lot_number_matches_trimmed_without_regard_to_case(engine):
    cid = company(engine)
    _receive_lot(engine, cid)
    out = read_list_stock(engine, cid, lot="  a-77 ")
    assert out.data == {"count": 1, "page": 1}
    assert [a.of for a in out.amounts if a.what == "value"] == ["Glass Jar @ Main Warehouse lot A-77"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_unknown_lot_gives_an_empty_answer(engine):
    cid = company(engine)
    _receive_lot(engine, cid)
    out = read_list_stock(engine, cid, lot="B-12")
    assert out.data == {"count": 0, "page": 1}
    assert out.amounts == []
    assert out.text == "No stock on hand."
