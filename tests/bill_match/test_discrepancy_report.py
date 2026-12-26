"""The discrepancy report: the worked story and each flag on its own.

Orders go through the order card's own commit and bills through the real card path;
receipt, return and credit rows are fixed rows, so these tests do not depend on the
cards that write them. Amounts cross with the names the contract declares.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core.contracts import check_answer
from erpclaw_purchases import discrepancy
from erpclaw_purchases import order_tables as ot

from match_cover_setup import (BOARD, CITY, DAY, FREIGHT, SUPPLIER, WIRE, add_item, add_supplier,
                               context, goods_bill, plant_credit, plant_receipt, plant_return,
                               plant_service_bill, report, service_order, set_tolerances,
                               stock_order)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def _stock(engine, lines=None):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        return stock_order(ctx, lines=lines)["number"]


def _goods_line(order_number, receipt, quantity="6", rate="30.00", item=BOARD):
    line = {"item": item, "quantity": quantity, "rate": rate, "order": order_number}
    if receipt is not None:
        line["receipt"] = receipt
    return line


def test_worked_story_flags_and_unbilled_value(engine):
    """10 boards at 30: 8 in with 1 rejected, 6 billed, 1 back, the tolerance
    widened to 50 and a 7th billed. Net received is 6, net billed is 7."""
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        order = _order(ctx, order_number)
        rid, rline = plant_receipt(ctx, order, "PRN-2026-00001", "7", rejected="1")
    assert goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001")],
                      ) == "BILL-2026-00001"
    with engine.begin() as conn:
        ctx = context(conn)
        plant_return(ctx, _order(ctx, order_number), rid, rline, "RTN-2026-00001", "1")
        set_tolerances(ctx, {"quantity_percent": "50"})
    assert goods_bill(engine, SUPPLIER,
                      [_goods_line(order_number, "PRN-2026-00001", quantity="1")],
                      ) == "BILL-2026-00002"
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert result.data["count"] == 1
        assert result.data["as_of"] == DAY.isoformat()
        assert result.data["lines"] == [{
            "order": order_number, "line": 1, "item": BOARD, "ordered": "10",
            "received": "6", "billed": "7", "returned": "1", "credited": "0",
            "flags": ["short_received", "over_billed", "rejected", "returned", "uncredited"]}]
        crossed = check_answer(discrepancy.GET_DISCREPANCY_REPORT, result)
        assert crossed == [{"what": "unbilled_value", "of": f"{order_number} line 1",
                            "value": "-30.00", "currency": "USD"}]


def _order(ctx, number):
    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == number)).mappings().one())


def test_short_received_alone_when_part_is_in_and_billed(engine):
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_receipt(ctx, _order(ctx, order_number), "PRN-2026-00001", "6")
    goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["short_received"]]
        [line] = result.data["lines"]
        assert (line["ordered"], line["received"], line["billed"]) == ("10", "6", "6")
        crossed = check_answer(discrepancy.GET_DISCREPANCY_REPORT, result)
        assert crossed[0]["value"] == "0.00"


def test_unbilled_alone_when_all_is_in_and_part_is_billed(engine):
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_receipt(ctx, _order(ctx, order_number), "PRN-2026-00001", "10")
    goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["unbilled"]]
        crossed = check_answer(discrepancy.GET_DISCREPANCY_REPORT, result)
        assert crossed[0]["value"] == "120.00"


def test_over_billed_and_uncredited_when_billed_above_received(engine):
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_receipt(ctx, _order(ctx, order_number), "PRN-2026-00001", "10")
        set_tolerances(ctx, {"quantity_percent": "50"})
    goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001", quantity="12")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["over_billed", "uncredited"]]
        crossed = check_answer(discrepancy.GET_DISCREPANCY_REPORT, result)
        assert crossed[0]["value"] == "-60.00"


def test_rejected_alone_when_all_accepted_is_billed(engine):
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_receipt(ctx, _order(ctx, order_number), "PRN-2026-00001", "10", rejected="1")
    goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001", quantity="10")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["rejected"]]


def test_returned_comes_with_short_received(engine):
    """A return takes back accepted goods, so net received stands below ordered."""
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        order = _order(ctx, order_number)
        rid, rline = plant_receipt(ctx, order, "PRN-2026-00001", "10")
        plant_return(ctx, order, rid, rline, "RTN-2026-00001", "2")
    goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001", quantity="8")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["short_received", "returned"]]
        [line] = result.data["lines"]
        assert (line["received"], line["billed"], line["returned"]) == ("8", "8", "2")


def test_credit_removes_over_billed_and_uncredited(engine):
    """10 in, 10 billed, 2 back with a credit of 2: billed nets to 8, which is
    what is kept, so no over billing and no credit due stay flagged."""
    order_number = _stock(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        order = _order(ctx, order_number)
        rid, rline = plant_receipt(ctx, order, "PRN-2026-00001", "10")
    number = goods_bill(engine, SUPPLIER, [_goods_line(order_number, "PRN-2026-00001",
                                                       quantity="10")])
    with engine.begin() as conn:
        ctx = context(conn)
        order = _order(ctx, order_number)
        plant_return(ctx, order, rid, rline, "RTN-2026-00001", "2")
        plant_credit(ctx, order, number, "PCN-2026-00001", 1, "2", clearing="60.00")
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["short_received", "returned"]]
        [line] = result.data["lines"]
        assert (line["billed"], line["credited"]) == ("8", "2")


def _service(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        add_item(ctx, FREIGHT)
        return service_order(ctx)["number"]


def test_service_line_over_ordered_flags_over_billed_and_uncredited(engine):
    order_number = _service(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_service_bill(ctx, _order(ctx, order_number), "BILL-2026-00001", [(1, "12", "28.00")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert [ln["flags"] for ln in result.data["lines"]] == [["over_billed", "uncredited"]]
        [line] = result.data["lines"]
        assert (line["ordered"], line["received"], line["billed"]) == ("10", "0", "12")


def test_fully_billed_service_line_flags_nothing(engine):
    order_number = _service(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        plant_service_bill(ctx, _order(ctx, order_number), "BILL-2026-00001", [(1, "10", "28.00")])
    with engine.begin() as conn:
        ctx = context(conn)
        result = report(ctx)
        assert result.data == {"count": 0, "as_of": DAY.isoformat(), "lines": []}
        assert result.amounts == []
        assert "No order lines flag a discrepancy" in result.text


def test_cancelled_orders_stay_off_and_filters_apply(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        first = stock_order(ctx)["number"]
        plant_receipt(ctx, _order(ctx, first), "PRN-2026-00001", "6")
        second = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4",
                                           "rate": "18.00"}])["number"]
        plant_receipt(ctx, _order(ctx, second), "PRN-2026-00002", "4", rate="18.00")
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.company_id == ctx.company_id,
            ot.purchase_order.c.number == second).values(status="cancelled"))
    with engine.begin() as conn:
        ctx = context(conn)
        assert report(ctx).data["count"] == 1
        assert report(ctx, order=second).data == {"count": 0, "as_of": DAY.isoformat(), "lines": []}
        only = report(ctx, order=first, supplier=SUPPLIER)
        assert only.data["count"] == 1
        assert only.data["lines"][0]["order"] == first
        assert report(ctx, as_of="2026-11-01").data["as_of"] == "2026-11-01"
        assert report(ctx, as_of="2026-11-01").data["count"] == 1


def test_two_flagged_lines_pass_the_check_of_the_contract_in_line_order(engine):
    """The read's own answer, as the door would check it: each line's unbilled value in the text, in line order."""
    order_number = _stock(engine, lines=[{"item": BOARD, "quantity": "10", "rate": "30.00"},
                                         {"item": WIRE, "quantity": "4", "rate": "18.00"}])
    with engine.begin() as conn:
        ctx = context(conn)
        order = _order(ctx, order_number)
        plant_receipt(ctx, order, "PRN-2026-00001", "10")
        plant_receipt(ctx, order, "PRN-2026-00002", "4", rate="18.00", line_no=2)
    with engine.begin() as conn:
        result = report(context(conn))
    assert [ln["flags"] for ln in result.data["lines"]] == [["unbilled"], ["unbilled"]]
    crossed = check_answer(discrepancy.GET_DISCREPANCY_REPORT, result)
    assert [(a["of"], a["value"]) for a in crossed] == [
        (f"{order_number} line 1", "300.00"), (f"{order_number} line 2", "72.00")]
