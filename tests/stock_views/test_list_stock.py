"""The stock list without text filters: rows, the total, the zero row left out, pages."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal
from stock_view_helpers import (amount_rows, company, figures_in_order, make_item, make_supplier, make_warehouse,
                                read_list_stock, receive, sell)

DAY = "2026-10-20"


def test_receipt_gives_one_row_with_a_total(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid)
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "100"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "TOTAL", "100"),
        ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert out.text.splitlines() == [
        "Widget @ Main Warehouse: 100 each on hand, 0 reserved, 100 available, 1,200.00 USD",
        "TOTAL: 100 each on hand, 1,200.00 USD. Cost of one on average: 12.00"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_two_warehouses_give_two_rows_in_position_order(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "70", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "30", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    out = read_list_stock(engine, cid)
    assert out.data == {"count": 2, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Widget @ Main Warehouse", "70"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "70"),
        ("value", "Widget @ Main Warehouse", "840.00"),
        ("on_hand", "Widget @ Leeds", "30"),
        ("reserved", "Widget @ Leeds", "0"),
        ("available", "Widget @ Leeds", "30"),
        ("value", "Widget @ Leeds", "360.00"),
        ("on_hand", "TOTAL", "100"),
        ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert out.text.splitlines() == [
        "Widget @ Main Warehouse: 70 each on hand, 0 reserved, 70 available, 840.00 USD",
        "Widget @ Leeds: 30 each on hand, 0 reserved, 30 available, 360.00 USD",
        "TOTAL: 100 each on hand, 1,200.00 USD. Cost of one on average: 12.00"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_a_row_at_zero_is_left_out(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "50", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    sell(engine, cid, "Acme Corporation", "Widget", "50", warehouse="Leeds")
    out = read_list_stock(engine, cid)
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


def test_two_items_give_no_total(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_item(engine, cid, "Gizmo", rate="60.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Gizmo", "quantity": "5", "rate": "60.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid)
    assert out.data == {"count": 2, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Gizmo @ Main Warehouse", "5"),
        ("reserved", "Gizmo @ Main Warehouse", "0"),
        ("available", "Gizmo @ Main Warehouse", "5"),
        ("value", "Gizmo @ Main Warehouse", "300.00"),
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "100"),
        ("value", "Widget @ Main Warehouse", "1200.00")]
    assert out.text.splitlines() == [
        "Gizmo @ Main Warehouse: 5 each on hand, 0 reserved, 5 available, 300.00 USD",
        "Widget @ Main Warehouse: 100 each on hand, 0 reserved, 100 available, 1,200.00 USD"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_warehouse_filter_shows_that_warehouse_only(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "70", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "30", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    out = read_list_stock(engine, cid, warehouse="Leeds")
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Widget @ Leeds", "30"),
        ("reserved", "Widget @ Leeds", "0"),
        ("available", "Widget @ Leeds", "30"),
        ("value", "Widget @ Leeds", "360.00"),
        ("on_hand", "TOTAL", "30"),
        ("value", "TOTAL", "360.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert out.text.splitlines() == [
        "Widget @ Leeds: 30 each on hand, 0 reserved, 30 available, 360.00 USD",
        "TOTAL: 30 each on hand, 360.00 USD. Cost of one on average: 12.00"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_unknown_warehouse_asks_with_the_warehouses_as_choices(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    with pytest.raises(Refusal) as exc:
        read_list_stock(engine, cid, warehouse="Nowhere")
    assert exc.value.code == "warehouse_unknown"
    assert exc.value.data["field"] == "warehouse"
    assert {c["label"] for c in exc.value.data["choices"]} == {"Main Warehouse", "Leeds"}


def test_pages_hold_fifty_rows(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    for n in range(1, 61):
        make_item(engine, cid, f"Part-{n:02d}", rate="1.00", method="fifo")
    for first in (1, 21, 41):
        receive(engine, cid, "Elm Bearing Foundry",
                [{"item": f"Part-{n:02d}", "quantity": "1", "rate": "1.00"} for n in range(first, first + 20)],
                DAY, warehouse="Main Warehouse")
    first = read_list_stock(engine, cid)
    assert first.data == {"count": 60, "page": 1}
    assert len(first.amounts) == 200
    assert first.text.splitlines()[0].startswith("Part-01 @ Main Warehouse: 1 each on hand")
    assert first.text.splitlines()[-1] == "Page 1 of 2; ask for page 2 to see more"
    assert figures_in_order(first.text, first.amounts, "USD")
    second = read_list_stock(engine, cid, page=2)
    assert second.data == {"count": 60, "page": 2}
    assert len(second.amounts) == 40
    assert second.text.splitlines()[0].startswith("Part-51 @ Main Warehouse: 1 each on hand")
    assert len(second.text.splitlines()) == 10
    assert figures_in_order(second.text, second.amounts, "USD")
    past = read_list_stock(engine, cid, page=3)
    assert past.data == {"count": 60, "page": 3}
    assert past.amounts == []
    assert past.text == "Page 3 is past the last page"


def test_total_covers_every_page(engine):
    cid = company(engine)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    for n in range(1, 56):
        name = f"Store-{n:02d}"
        make_warehouse(engine, cid, name, default=(n == 1))
        receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "1", "rate": "12.00"}],
                DAY, warehouse=name)
    out = read_list_stock(engine, cid, page=2)
    assert out.data == {"count": 55, "page": 2}
    assert len(out.text.splitlines()) == 6
    assert out.text.splitlines()[-1] == "TOTAL: 55 each on hand, 660.00 USD. Cost of one on average: 12.00"
    assert amount_rows(out.amounts)[-3:] == [("on_hand", "TOTAL", "55"), ("value", "TOTAL", "660.00"),
                                        ("average_cost", "TOTAL", "12.00")]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_no_stock_gives_an_empty_answer(engine):
    out = read_list_stock(engine, company(engine))
    assert out.data == {"count": 0, "page": 1}
    assert out.amounts == []
    assert out.text == "No stock on hand."
