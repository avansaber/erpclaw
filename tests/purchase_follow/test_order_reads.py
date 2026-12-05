"""The order reads: one order with its lines and progress, and the order list.

Played against the figures of the two-line order with part progress, the
changed order with three lines, and the cancelled and closed orders of the
bulk close.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import contracts as core_contracts
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import order_reads
from erpclaw_purchases import order_tables as ot

from follow_setup import (BOARD, DAY, DELIVERY, HOUSING, SUPPLIER, WIRE, add_supplier, commit_order, context,
                          make_stock, mark_status, plant_bill, plant_receipt, refresh, stock_order)

USD = "USD"


def _get(ctx, order: str):
    inp = order_reads.GetPurchaseOrder.model_validate({"order": order})
    return order_reads.get_purchase_order(ctx, inp), inp


def _list(ctx, **fields):
    inp = order_reads.ListPurchaseOrders.model_validate(fields)
    return order_reads.list_purchase_orders(ctx, inp), inp


def _amounts(contract, result):
    return core_contracts.check_answer(contract, result)


def test_get_two_line_order_with_part_progress(engine):
    """Six boards at 30 and four wires at 28, six boards and two wires in, the
    boards billed: totals, values and the second line's trio."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx, lines=[{"item": BOARD, "quantity": "6", "rate": "30.00"},
                                        {"item": WIRE, "quantity": "4", "rate": "28.00"}])
        plant_receipt(ctx, order, "PRN-2026-00001", "6", rate="30.00")
        plant_receipt(ctx, order, "PRN-2026-00002", "2", rate="28.00", line_no=2)
        plant_bill(ctx, order, "BILL-2026-00001", [(1, "6", "30.00", Decimal("180.00"))])
        assert refresh(ctx, order) == "partly_received"
        result, _ = _get(ctx, order["number"])
        assert result.data["number"] == order["number"]
        assert result.data["supplier"] == SUPPLIER
        assert result.data["status"] == "partly_received"
        assert result.data["total"] == "292.00"
        assert result.data["revision"] == 1
        assert result.data["sent_at"] is None and result.data["confirmed_at"] is None
        assert result.data["confirmation_no"] is None
        assert [(ln["line"], ln["item"]) for ln in result.data["lines"]] == [(1, BOARD), (2, WIRE)]
        assert result.data["lines"][1]["still_due"] == "2"
        assert _amounts(order_reads.GET_PURCHASE_ORDER, result) == [
            {"what": "total", "of": None, "value": "292.00", "currency": USD},
            {"what": "received_value", "of": None, "value": "236.00", "currency": USD},
            {"what": "billed_value", "of": None, "value": "180.00", "currency": USD},
            {"what": "line_total", "of": "1", "value": "180.00", "currency": USD},
            {"what": "received_value", "of": "1", "value": "180.00", "currency": USD},
            {"what": "still_due", "of": "1", "value": "0", "currency": USD, "kind": "quantity"},
            {"what": "line_total", "of": "2", "value": "112.00", "currency": USD},
            {"what": "received_value", "of": "2", "value": "56.00", "currency": USD},
            {"what": "still_due", "of": "2", "value": "2", "currency": USD, "kind": "quantity"}]


def test_get_fresh_order_shows_ordered_only(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        result, _ = _get(ctx, order["number"])
        assert result.data["status"] == "submitted"
        assert result.data["lines"][0]["received"] == "0"
        assert result.data["lines"][0]["billed"] == "0"
        assert result.data["lines"][0]["still_due"] == "10"
        assert _amounts(order_reads.GET_PURCHASE_ORDER, result) == [
            {"what": "total", "of": None, "value": "300.00", "currency": USD},
            {"what": "received_value", "of": None, "value": "0.00", "currency": USD},
            {"what": "billed_value", "of": None, "value": "0.00", "currency": USD},
            {"what": "line_total", "of": "1", "value": "300.00", "currency": USD},
            {"what": "received_value", "of": "1", "value": "0.00", "currency": USD},
            {"what": "still_due", "of": "1", "value": "10", "currency": USD, "kind": "quantity"}]


def test_get_unknown_order_asks_with_choices(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        with pytest.raises(Refusal) as caught:
            _get(ctx, "PO-2026-00999")
        assert caught.value.code == "order_unknown"
        assert order["number"] in caught.value.message


def test_list_open_orders_newest_first_with_open_values(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        first = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        plant_receipt(ctx, first, "PRN-2026-00001", "2", rate="18.00")
        plant_bill(ctx, first, "BILL-2026-00001", [(1, "2", "18.00", Decimal("36.00"))])
        assert refresh(ctx, first) == "partly_received"
        make_stock(ctx, HOUSING)
        second = commit_order(ctx, {"supplier": SUPPLIER, "delivery_date": DELIVERY,
                                    "lines": [{"item": HOUSING, "quantity": "1", "rate": "120.00"}]})
        result, _ = _list(ctx)
        assert result.data["count"] == 2
        assert result.data["supplier_name"] is None
        assert [r["number"] for r in result.data["orders"]] == [second["number"], first["number"]]
        assert [r["open_value"] for r in result.data["orders"]] == ["120.00", "36.00"]
        assert _amounts(order_reads.LIST_PURCHASE_ORDERS, result) == [
            {"what": "total", "of": None, "value": "192.00", "currency": USD},
            {"what": "open_value", "of": None, "value": "156.00", "currency": USD},
            {"what": "total", "of": second["number"], "value": "120.00", "currency": USD},
            {"what": "open_value", "of": second["number"], "value": "120.00", "currency": USD},
            {"what": "total", "of": first["number"], "value": "72.00", "currency": USD},
            {"what": "open_value", "of": first["number"], "value": "36.00", "currency": USD}]


def test_list_status_filter_and_final_orders(engine):
    """A cancelled and a closed order leave the open list; their open value is
    still total less billed plus credited."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        part = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        plant_receipt(ctx, part, "PRN-2026-00001", "2", rate="18.00")
        plant_bill(ctx, part, "BILL-2026-00001", [(1, "2", "18.00", Decimal("36.00"))])
        mark_status(ctx, part, "closed")
        untouched = stock_order(ctx, lines=[{"item": BOARD, "quantity": "2", "rate": "30.00"}])
        mark_status(ctx, untouched, "cancelled")
        live = stock_order(ctx, lines=[{"item": WIRE, "quantity": "1", "rate": "18.00"}])
        opened, _ = _list(ctx)
        assert [r["number"] for r in opened.data["orders"]] == [live["number"]]
        cancelled, _ = _list(ctx, status="cancelled")
        assert cancelled.data["count"] == 1
        assert _amounts(order_reads.LIST_PURCHASE_ORDERS, cancelled) == [
            {"what": "total", "of": None, "value": "60.00", "currency": USD},
            {"what": "open_value", "of": None, "value": "60.00", "currency": USD},
            {"what": "total", "of": untouched["number"], "value": "60.00", "currency": USD},
            {"what": "open_value", "of": untouched["number"], "value": "60.00", "currency": USD}]
        everything, _ = _list(ctx, status="all")
        assert everything.data["count"] == 3
        assert _amounts(order_reads.LIST_PURCHASE_ORDERS, everything) == [
            {"what": "total", "of": None, "value": "150.00", "currency": USD},
            {"what": "open_value", "of": None, "value": "114.00", "currency": USD},
            {"what": "total", "of": live["number"], "value": "18.00", "currency": USD},
            {"what": "open_value", "of": live["number"], "value": "18.00", "currency": USD},
            {"what": "total", "of": untouched["number"], "value": "60.00", "currency": USD},
            {"what": "open_value", "of": untouched["number"], "value": "60.00", "currency": USD},
            {"what": "total", "of": part["number"], "value": "72.00", "currency": USD},
            {"what": "open_value", "of": part["number"], "value": "36.00", "currency": USD}]


def test_list_with_supplier_names_it(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_supplier(ctx, "City Power")
        stock_order(ctx)
        stock_order(ctx, supplier="City Power",
                    lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        result, _ = _list(ctx, supplier="City Power")
        assert result.data["count"] == 1
        assert result.data["supplier_name"] == "City Power"
        assert result.data["orders"][0]["supplier"] == "City Power"
        assert "City Power" in result.text
        with pytest.raises(Refusal) as caught:
            _list(ctx, supplier="No Such Supplier")
        assert caught.value.code == "supplier_unknown"


def test_list_on_empty_books_and_empty_filter(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        result, _ = _list(ctx)
        assert result.text == "There are no purchase orders yet."
        assert result.data == {"count": 0, "supplier_name": None}
        assert result.amounts == []
        add_supplier(ctx)
        stock_order(ctx)
        result, _ = _list(ctx, status="cancelled")
        assert result.text == "Cancelled purchase orders: none."
        assert result.data == {"count": 0, "supplier_name": None}


def test_list_shows_first_200_and_totals_every_row(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        supplier = add_supplier(ctx)
        for n in range(205):
            ctx.conn.execute(ot.purchase_order.insert().values(
                id=new_id(), company_id=ctx.company_id, number=f"PO-2026-{n:05d}",
                supplier_id=supplier["id"], order_date=DAY, delivery_date=DAY, currency="USD",
                untaxed=Decimal("10.00"), tax=Decimal("0.00"), total=Decimal("10.00"),
                status="submitted", revision=1, created_at=now()))
        result, _ = _list(ctx)
        assert result.data["count"] == 200
        assert "first 200 shown" in result.text
        assert _amounts(order_reads.LIST_PURCHASE_ORDERS, result)[:2] == [
            {"what": "total", "of": None, "value": "2050.00", "currency": USD},
            {"what": "open_value", "of": None, "value": "2050.00", "currency": USD}]


def test_reads_sit_in_the_purchase_orders_area():
    load_plugins()
    manifest = REGISTRY.plugins["purchases"].manifest
    for name, place in order_reads.DECLARES["tool_areas"].items():
        assert manifest.tool_areas[name] == place
        assert REGISTRY.contracts[name].effect == "read"
