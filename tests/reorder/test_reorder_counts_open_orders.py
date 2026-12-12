"""Open purchase orders count toward reorder availability: an order covers the shortfall it
was made for, in its own warehouse, so the read, the daily line and the order card stop
proposing it again."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_purchases import order_tables as ot

from reorder_books import DAY, amounts, due_line, fresh, plant_open_line, proposals, refused, set_level

SUPPLIER = "Elm Bearing Foundry"
DELIVERY = "2026-11-20"


def _order(b, lines):
    return b.run("create_purchase_order", supplier=SUPPLIER, delivery_date=DELIVERY, lines=lines)


def _sell(b, item, quantity, warehouse=None):
    line = {"item": item, "quantity": quantity, "rate": "20.00"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    return b.run("create_invoice", customer="Acme Corporation", items=[line])


def _stored_line(b, number):
    with b.engine.connect() as conn:
        order = dict(conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == b.company,
            ot.purchase_order.c.number == number)).mappings().one())
        return dict(conn.execute(select(ot.purchase_order_line).where(
            ot.purchase_order_line.c.company_id == b.company,
            ot.purchase_order_line.c.order_id == order["id"])).mappings().one())


def test_an_order_covers_the_shortfall(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="15", quantity="10")
    _sell(b, "Widget", "90")
    found = proposals(b)
    assert found.data == {"count": 1}
    assert "Widget @ Main Warehouse: 10 available of level 15, suggested 10." in found.text
    _order(b, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    found = proposals(b)
    assert found.data == {"count": 0}
    assert found.text == "No items sit at or under their reorder level."
    assert due_line(b) == {"count": 0, "summary": "No items sit at or under their reorder level."}


def test_a_part_order_lowers_the_top_up(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="15", quantity="10", maximum="40")
    _sell(b, "Widget", "90")
    assert amounts(proposals(b)) == [
        ("available", "Widget @ Main Warehouse", "10"),
        ("level", "Widget @ Main Warehouse", "15"),
        ("suggested", "Widget @ Main Warehouse", "30")]
    _order(b, [{"item": "Widget", "quantity": "4", "rate": "12.00"}])
    assert amounts(proposals(b)) == [
        ("available", "Widget @ Main Warehouse", "14"),
        ("level", "Widget @ Main Warehouse", "15"),
        ("suggested", "Widget @ Main Warehouse", "26")]


def test_order_from_proposals_orders_once(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="10", maximum="20", supplier=SUPPLIER)
    _sell(b, "Widget", "90")
    assert amounts(proposals(b))[2] == ("suggested", "Widget @ Main Warehouse", "10")
    _, out = b.run("order_from_proposals", delivery_date=DELIVERY)
    assert out.data == {"numbers": ["PO-2026-00001"], "count": 1}
    line = _stored_line(b, "PO-2026-00001")
    assert (line["quantity"], line["rate"]) == (Decimal("10"), Decimal("20.00"))
    assert line["warehouse_id"] == b.ids["Main Warehouse"]
    assert proposals(b).data == {"count": 0}
    hit = refused(b, "order_from_proposals", {"delivery_date": DELIVERY})
    assert hit.code == "nothing_to_order"
    assert hit.message == "No items sit at or under their reorder level, so there is nothing to order."


def test_an_order_counts_in_its_named_warehouse_only(engine):
    b = fresh(engine)
    b.warehouse("East Store", b.stock_account("1132", "East Inventory"))
    set_level(b, item="Widget", warehouse="Main Warehouse", level="15", quantity="10")
    set_level(b, item="Widget", warehouse="East Store", level="5", quantity="10")
    _sell(b, "Widget", "90", warehouse="Main Warehouse")
    found = proposals(b)
    assert found.data == {"count": 2}
    assert amounts(found) == [
        ("available", "Widget @ East Store", "0"),
        ("level", "Widget @ East Store", "5"),
        ("suggested", "Widget @ East Store", "10"),
        ("available", "Widget @ Main Warehouse", "10"),
        ("level", "Widget @ Main Warehouse", "15"),
        ("suggested", "Widget @ Main Warehouse", "10")]
    _order(b, [{"item": "Widget", "quantity": "10", "rate": "12.00", "warehouse": "East Store"}])
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "10"),
        ("level", "Widget @ Main Warehouse", "15"),
        ("suggested", "Widget @ Main Warehouse", "10")]


def test_old_lines_without_a_warehouse_count_where_receipts_put_them(engine):
    b = fresh(engine)
    b.warehouse("East Store", b.stock_account("1132", "East Inventory"))
    set_level(b, item="Widget", warehouse="Main Warehouse", level="15", quantity="10")
    set_level(b, item="Widget", warehouse="East Store", level="5", quantity="10")
    _sell(b, "Widget", "90", warehouse="Main Warehouse")
    plant_open_line(b, "Widget", "10", "12.00")
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ East Store", "0"),
        ("level", "Widget @ East Store", "5"),
        ("suggested", "Widget @ East Store", "10")]
    b.item("Bolt", "5.00", default_warehouse=b.ids["East Store"])
    b.receive("Bolt", "East Store", "10", "3.00", DAY)
    set_level(b, item="Bolt", warehouse="East Store", level="15", quantity="10")
    assert amounts(proposals(b)) == [
        ("available", "Bolt @ East Store", "10"),
        ("level", "Bolt @ East Store", "15"),
        ("suggested", "Bolt @ East Store", "10"),
        ("available", "Widget @ East Store", "0"),
        ("level", "Widget @ East Store", "5"),
        ("suggested", "Widget @ East Store", "10")]
    plant_open_line(b, "Bolt", "10", "3.00")
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ East Store", "0"),
        ("level", "Widget @ East Store", "5"),
        ("suggested", "Widget @ East Store", "10")]


def test_an_order_with_no_warehouse_warns_when_no_default(engine):
    from sqlalchemy import update

    from erpclaw_stock import tables as t

    b = fresh(engine)
    b.warehouse("East Store", b.stock_account("1132", "East Inventory"))
    with b.engine.begin() as conn:
        conn.execute(update(t.warehouse).where(
            t.warehouse.c.company_id == b.company).values(is_default=False))
    set_level(b, item="Widget", warehouse="Main Warehouse", level="15", quantity="10")
    _sell(b, "Widget", "90", warehouse="Main Warehouse")
    card, out = _order(b, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    assert out.status == "committed", (out.status, out.text)
    assert _stored_line(b, out.data["number"])["warehouse_id"] is None
    assert ("No warehouse is named for Widget, and these books have no default warehouse, "
            "so reorder proposals do not count this line.") in card.card["warnings"]
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "10"),
        ("level", "Widget @ Main Warehouse", "15"),
        ("suggested", "Widget @ Main Warehouse", "10")]
