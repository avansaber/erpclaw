"""Material requirements from sales and work orders through the registered services."""
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.plugins import call_service
from erpclaw_manufacturing import tables as t

from work_order_books import MAIN, Shop

TODAY = date(2026, 11, 15)


@pytest.fixture
def shop(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY.isoformat())
    books = Shop(engine, "Leaf-A", "Leaf-B", "Sub", "Widget")
    books.bom("Sub", ("Leaf-A", "1"))
    books.bom("Widget", ("Sub", "2"), ("Leaf-B", "3"))
    return books


def sale(shop, quantity="10", days=10, item="Widget", *, lines=None):
    return shop.play("create_sales_order", customer="Acme Corporation",
                     delivery_date=(TODAY + timedelta(days=days)).isoformat(),
                     items=lines or [{"item": item, "quantity": quantity}])["data"]["number"]


def demand(shop):
    with shop.engine.connect() as conn:
        return call_service(shop.ctx(conn), "purchases", "manufacturing.component_demand",
                            {"as_of": TODAY.isoformat()})


def quantities(result, key="demand"):
    rows = result[key]
    assert all(row["warehouse"] == MAIN for row in rows), rows
    assert len({(r["item_id"], r["warehouse_id"]) for r in rows}) == len(rows)
    return {r["item"]: r["quantity"] for r in rows}


@pytest.mark.parametrize("with_sales", [True, False], ids=["sales_on", "sales_off"])
def test_open_order_unconsumed_components(shop, with_sales):
    """Cases 1, 7, 21. Partial completion with scrap, and closed, cancelled and draft orders."""
    if not with_sales:
        with shop.engine.begin() as conn:
            conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "sales").values(status="disabled"))
    shop.received("Sub", "10", "1")
    shop.received("Leaf-B", "15", "1")
    number = shop.released("Widget", "10")
    shop.play("complete_work_order", order=number, good="4", scrapped="1")
    if with_sales:
        shop.play("close_work_order", order=shop.released("Widget", "10"))
        shop.play("cancel_work_order", order=shop.order("Widget", "10"))
    result = demand(shop)
    assert quantities(result) == {"Leaf-A": "12", "Leaf-B": "18"}
    assert {r["needed_date"] for r in result["demand"]} == {TODAY.isoformat()}

    if with_sales:
        shop.play("close_work_order", order=number)
        assert demand(shop)["demand"] == []
        shop.order("Widget", "10")
        assert quantities(demand(shop)) == {"Leaf-A": "20", "Leaf-B": "30"}


def test_sales_demand_explodes_level_by_level(shop):
    """Cases 2 and 5. Apply the horizon and subtract lead time at each level."""
    sale(shop)
    result = demand(shop)
    assert quantities(result, "planned") == {"Widget": "10", "Sub": "20"}
    assert quantities(result) == {"Leaf-A": "20", "Leaf-B": "30"}
    shop.play("set_planning_settings", lead_days=7, horizon_days=30)
    sale(shop, days=31)
    result = demand(shop)
    assert quantities(result, "planned") == {"Widget": "10", "Sub": "20"}
    assert quantities(result) == {"Leaf-A": "20", "Leaf-B": "30"}
    assert {row["item"]: row["needed_date"] for key in ("planned", "demand") for row in result[key]} == {
        "Widget": "2026-11-18", "Sub": "2026-11-11", "Leaf-B": "2026-11-11", "Leaf-A": "2026-11-04"}


def test_reserved_finished_stock_nets_once(shop):
    """Case 3. A counted order's lines share its hold in due-date and line order, once in all."""
    shop.received("Widget", "8", "1")
    counted = sale(shop, lines=[{"item": "Widget", "quantity": "4"}, {"item": "Widget", "quantity": "6"}])
    later = sale(shop, quantity="3", days=91)
    before = shop.card("create_planned_work_orders")

    def hold(quantity, **fields):
        return shop.play("reserve_stock", item="Widget", quantity=quantity, purpose="Job", **fields)["data"]["number"]

    hold("3", order=later)
    assert quantities(demand(shop), "planned")["Widget"] == "5"
    fresh = shop.approve(before)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh

    job = hold("2")
    assert quantities(demand(shop), "planned")["Widget"] == "7"
    before_release = shop.card("create_planned_work_orders")
    shop.play("release_reservation", reservation=job)
    assert quantities(demand(shop), "planned")["Widget"] == "5"
    fresh = shop.approve(before_release)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh

    shop.play("cancel_sales_order", order=later)
    assert quantities(demand(shop), "planned")["Widget"] == "2"
    used = hold("2")
    outside = sale(shop, quantity="2", days=91)
    shop.play("deliver_order", order=outside,
              items=[{"item": "Widget", "quantity": "2", "reservation": used}])
    assert quantities(demand(shop), "planned")["Widget"] == "4"

    job = hold("3")
    hold("3", order=counted)
    result = demand(shop)
    assert quantities(result, "planned")["Widget"] == "7"
    assert {table for table, _ in result["read_set"]} >= {
        "sales_order", "stock_reservation", "stock_reservation_use", "stock_reservation_release", "stock_ledger_entry",
    }
    with shop.engine.connect() as conn:
        held = call_service(shop.ctx(conn), "manufacturing", "stock.open_reservations",
                            {"item": shop.ids["Widget"], "warehouse": shop.ids[MAIN]})
    assert {row["order_number"]: row["quantity"] for row in held["reservations"]} == {None: "3", counted: "3"}
    shop.play("release_reservation", reservation=job)
    shop.received("Widget", "4", "1")
    hold("7", order=counted)
    result = demand(shop)
    assert result["planned"] == result["demand"] == []


@pytest.mark.parametrize("first", ["Widget", "Sub"])
def test_earlier_line_takes_available_first(shop, first):
    """Cases 4 and 17. Direct and nested demand share one stock balance."""
    shop.received("Sub", "4", "1")
    sale(shop, "4" if first == "Sub" else "10", days=5, item=first)
    sale(shop, days=9)
    result = demand(shop)
    expected = "20" if first == "Sub" else "36"
    assert quantities(result, "planned")["Sub"] == expected
    assert quantities(result) == {"Leaf-A": expected, "Leaf-B": "30" if first == "Sub" else "60"}
    assert next(r["needed_date"] for r in result["demand"] if r["item"] == "Leaf-A") == (
        "2026-11-24" if first == "Sub" else "2026-11-20")


def test_a_loop_branch_stops_and_the_read_answers(shop):
    """Case 6. One cyclic branch, with the other bill lines still contributing."""
    for item in ("Loop-A", "Loop-B"):
        shop.stock_item(item)
    with shop.engine.begin() as conn:
        widget = conn.execute(select(t.revision.c.id).where(
            t.revision.c.finished_item_id == shop.ids["Widget"])).scalar_one()
        for item, other in (("Loop-A", "Loop-B"), ("Loop-B", "Loop-A")):
            revision = new_id()
            conn.execute(t.revision.insert().values(id=revision, company_id=shop.company,
                         finished_item_id=shop.ids[item], warehouse_id=shop.ids[MAIN], rev_no=1, created_at=now()))
            conn.execute(t.line.insert().values(id=new_id(), company_id=shop.company,
                         rev_id=revision, line_no=1, component_item_id=shop.ids[other], qty="1"))
        conn.execute(t.line.insert().values(id=new_id(), company_id=shop.company,
                     rev_id=widget, line_no=3, component_item_id=shop.ids["Loop-A"], qty="1"))
    sale(shop)
    result = demand(shop)
    assert quantities(result) == {"Leaf-A": "20", "Leaf-B": "30"}
    assert result["loops"] == 1


def test_a_sales_line_with_no_bill_gives_no_demand(shop):
    """Case 18. Sales for a bought item do not create component demand."""
    sale(shop, item="Leaf-B")
    result = demand(shop)
    assert result["demand"] == result["planned"] == []
    assert result["skipped_no_warehouse"] == 0


def test_a_deeper_open_work_order_counts_as_supply(shop):
    """Case 23. A released Sub covers half its parent's need and keeps its own frozen component."""
    shop.released("Sub", "10", warehouse=MAIN, lines=[{"component": "Leaf-B", "qty": "1"}])
    sale(shop)
    result = demand(shop)
    assert quantities(result, "planned") == {"Widget": "10", "Sub": "10"}
    assert quantities(result) == {"Leaf-A": "10", "Leaf-B": "40"}
    assert next(r["needed_date"] for r in result["demand"] if r["item"] == "Leaf-B") == TODAY.isoformat()
