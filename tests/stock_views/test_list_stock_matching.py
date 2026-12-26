"""The stock list by item text: by code, by part of a name, and the total's rule."""
from __future__ import annotations

from stock_view_helpers import (amount_rows, company, figures_in_order, make_item, make_supplier, make_warehouse,
                                read_list_stock, receive)

DAY = "2026-10-20"


def test_item_text_finds_by_part_of_a_name(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_item(engine, cid, "Gizmo", rate="60.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Gizmo", "quantity": "5", "rate": "60.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Widg")
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "100"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "TOTAL", "100"),
        ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_item_text_finds_by_code(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Bolt M8x30", rate="0.40", method="fifo", code="BLT-M8-030")
    make_item(engine, cid, "Gizmo", rate="60.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Bolt M8x30", "quantity": "200", "rate": "0.40"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Gizmo", "quantity": "5", "rate": "60.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="m8-030")
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Bolt M8x30 @ Main Warehouse", "200"),
        ("reserved", "Bolt M8x30 @ Main Warehouse", "0"),
        ("available", "Bolt M8x30 @ Main Warehouse", "200"),
        ("value", "Bolt M8x30 @ Main Warehouse", "80.00"),
        ("on_hand", "TOTAL", "200"),
        ("value", "TOTAL", "80.00"),
        ("average_cost", "TOTAL", "0.40")]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_two_items_matching_give_no_total(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Red Widget", rate="12.00", method="fifo")
    make_item(engine, cid, "Blue Widget", rate="12.00", method="fifo")
    make_item(engine, cid, "Gizmo", rate="60.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Red Widget", "quantity": "10", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Blue Widget", "quantity": "20", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Gizmo", "quantity": "5", "rate": "60.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Widget")
    assert out.data == {"count": 2, "page": 1}
    assert [a.of for a in out.amounts if a.what == "on_hand"] == ["Blue Widget @ Main Warehouse",
                                                                  "Red Widget @ Main Warehouse"]
    assert all(a.of != "TOTAL" for a in out.amounts)
    assert figures_in_order(out.text, out.amounts, "USD")


def test_item_text_with_no_match_gives_an_empty_answer(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Zircon")
    assert out.data == {"count": 0, "page": 1}
    assert out.amounts == []
    assert out.text == "No stock on hand."
