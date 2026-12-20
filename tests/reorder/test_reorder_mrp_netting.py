"""Reorder proposals join components with levels, stock, bins and warehouse-specific inflow."""
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core.plugins import disable_plugin
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import reorder
from erpclaw_stock import bins, service as stock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manufacturing"))
from test_planning_demand import TODAY, sale
from work_order_books import D, MAIN, Shop

ELM = "Elm"


@pytest.fixture
def shop(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY.isoformat())
    b = Shop(engine, "Leaf-A", "Leaf-B", "Widget")
    b.play("add_supplier", name=ELM)
    return b


def level(shop, **fields):
    shop.play("set_reorder_level", item="Leaf-B", warehouse=MAIN, level="10", quantity="50",
              supplier=ELM, **fields)


def listing(shop):
    return shop.read("list_reorder_proposals")


def figures(out, item):
    return {a["what"]: a["value"] for a in out["amounts"] if a["of"] == f"{item} @ {MAIN}"}


@pytest.mark.parametrize("multiple", [None, "12"])
def test_one_row_for_level_and_demand_together(shop, multiple):
    """Case 11. Both sides of the greater-of rule, with rounding after the comparison."""
    shop.received("Leaf-B", "5", "1")
    level(shop, multiple=multiple)
    shop.bom("Widget", ("Leaf-B", "1"))
    sale(shop, "30")
    initial = listing(shop)
    assert initial["data"] == {"count": 1}
    first = "60" if multiple else "50"
    assert figures(initial, "Leaf-B")["suggested"] == first
    sale(shop, "50")
    assert figures(listing(shop), "Leaf-B")["suggested"] == ("84" if multiple else "75")
    assert initial["text"].startswith("1 item needs ordering:")
    assert figures(initial, "Leaf-B") == {"available": "5", "level": "10", "demand": "30", "suggested": first}
    shop.received("Leaf-B", "6", "1")
    assert figures(listing(shop), "Leaf-B")["suggested"] == ("72" if multiple else "69")


@pytest.mark.parametrize("inflow_here", [True, False])
def test_demand_row_without_a_level(shop, inflow_here):
    """Cases 12 and 15. Only the same warehouse's open purchase offsets component demand."""
    shop.received("Leaf-A", "4", "1")
    if inflow_here:
        shop.received("Leaf-B", "5", "1")
        level(shop)
    else:
        with shop.engine.begin() as conn:
            stock.create_warehouse(shop.ctx(conn), "East Warehouse")
    shop.play("create_purchase_order", supplier=ELM, delivery_date="2026-11-20",
              lines=[{"item": "Leaf-A", "quantity": "6", "rate": "1",
                      "warehouse": MAIN if inflow_here else "East Warehouse"}])
    shop.bom("Widget", ("Leaf-A", "2"))
    sale(shop)
    out = listing(shop)
    assert figures(out, "Leaf-A") == {"available": "10" if inflow_here else "4", "demand": "20",
                                     "suggested": "10" if inflow_here else "16"}
    assert ("Demand 20 for Leaf-A at Main Warehouse: no reorder level is set, so the shortfall is suggested."
            in out["text"])
    if inflow_here:
        card = shop.card("order_from_proposals", delivery_date="2026-11-22")
        assert "hand" in dict(shop.rows(card))["Leaf-A"]
        assert shop.needs(card)["amount"] == "50.00"
        posted = shop.approve(card)
        assert posted["kind"] == "posted", posted
        assert posted["data"]["count"] == 1
        with shop.engine.connect() as conn:
            line = conn.execute(select(ot.purchase_order_line).join(
                ot.purchase_order, ot.purchase_order.c.id == ot.purchase_order_line.c.order_id).where(
                ot.purchase_order.c.number == posted["data"]["numbers"][0])).mappings().one()
        assert (line["item_id"], line["warehouse_id"], line["quantity"]) == (
            shop.ids["Leaf-B"], shop.ids[MAIN], D("50"))


@pytest.mark.parametrize("quarantine", [False, True], ids=["level_only", "quarantine"])
def test_manufacturing_off_rows_as_today(shop, quarantine):
    """Cases 13 and 14. Preserve the level-only read, and remove stock in quarantine when present."""
    with shop.engine.begin() as conn:
        disable_plugin(conn, "manufacturing")
    shop.received("Leaf-B", "5", "1")
    level(shop)
    out = listing(shop)
    assert out["text"] == ("1 item sits at or under its reorder level:\n"
                           "  Leaf-B @ Main Warehouse: 5 available of level 10, suggested 50.")
    assert figures(out, "Leaf-B") == {"available": "5", "level": "10", "suggested": "50"}
    if not quarantine:
        return
    shop.received("Leaf-B", "15", "1")
    shop.play("add_bin", warehouse=MAIN, code="Q-01", kind="quarantine")
    shop.play("move_between_bins", warehouse=MAIN, item="Leaf-B", quantity="15", to_bin="Q-01")
    with shop.engine.connect() as conn:
        stock_in_bins = bins.bin_quantities(shop.ctx(conn), shop.ids["Leaf-B"], shop.ids[MAIN])
    assert [(row["code"], row["qty"]) for row in stock_in_bins["bins"]] == [("Q-01", D("15"))]
    assert figures(listing(shop), "Leaf-B") == {"available": "5", "level": "10", "suggested": "50"}


def test_daily_line_words_with_demand_rows(shop):
    """Cases 19 and 20. With no levels, the daily read and list count the same demand rows."""
    def daily():
        with shop.engine.connect() as conn:
            return reorder.reorder_due_work_fn(shop.ctx(conn), reorder.ReorderDueWorkIn())

    assert daily() == {"count": 0, "summary": "No items sit at or under their reorder level."}
    shop.received("Leaf-A", "4", "1")
    shop.bom("Widget", ("Leaf-A", "2"))
    sale(shop)
    out = listing(shop)
    assert figures(out, "Leaf-A") == {"available": "4", "demand": "20", "suggested": "16"}
    assert daily() == {"count": 1, "summary": "1 item needs ordering."}
    shop.bom("Widget", ("Leaf-A", "2"), ("Leaf-B", "3"))
    assert daily() == {"count": 2, "summary": "2 items need ordering."}
