"""One order for each warehouse and preferred supplier on one card; a proposal with no supplier is shown and
not ordered; the items field narrows the card; the approval amount is the orders' totals."""
from __future__ import annotations

from decimal import Decimal

from proposal_order_books import (approve, figures, fresh, order_count, orders, propose, rows, sell,
                                  set_level, supplier)

BY_HAND = "no supplier: order it by hand"


def _two_low(b, gizmo_supplier):
    """Widget and Gizmo both under their levels: Widget suggests 50, Gizmo 90."""
    set_level(b, item="Widget", level="20", quantity="50", supplier="Elm Bearing Foundry")
    fields = {"supplier": gizmo_supplier} if gizmo_supplier else {}
    set_level(b, item="Gizmo", level="100", quantity="20", **fields)
    sell(b, "Widget", "85", "20.00")
    sell(b, "Gizmo", "70", "60.00")


def test_two_suppliers_give_two_orders_on_one_card(engine):
    b = fresh(engine)
    supplier(b, "Harbor Paper Supply")
    _two_low(b, "Harbor Paper Supply")
    card = propose(b)
    assert rows(card) == [
        ("Delivery date", "20 Nov 2026"),
        ("Supplier", "Elm Bearing Foundry"), ("Warehouse", "Main Warehouse"),
        ("Widget", "50 x 20.00 = 1,000.00"), ("Total", "1,000.00 USD"),
        ("Supplier", "Harbor Paper Supply"), ("Warehouse", "Main Warehouse"),
        ("Gizmo", "90 x 60.00 = 5,400.00"), ("Total", "5,400.00 USD"),
        ("All orders", "6,400.00 USD")]
    assert [f for f in figures(card) if f[1]] == [
        ("Widget", ["20.00", "1000.00"]), ("Total", ["1000.00"]),
        ("Gizmo", ["60.00", "5400.00"]), ("Total", ["5400.00"]), ("All orders", ["6400.00"])]
    assert card.card["needs"] == {"amount": "6400.00"}
    assert order_count(b) == 0
    out = approve(b, card)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"numbers": ["PO-2026-00001", "PO-2026-00002"], "count": 2}
    assert orders(b) == [
        {"number": "PO-2026-00001", "supplier": "Elm Bearing Foundry", "status": "submitted",
         "total": Decimal("1000.00"), "lines": [("Widget", Decimal("50"), Decimal("20.00"))]},
        {"number": "PO-2026-00002", "supplier": "Harbor Paper Supply", "status": "submitted",
         "total": Decimal("5400.00"), "lines": [("Gizmo", Decimal("90"), Decimal("60.00"))]}]


def test_one_supplier_gets_one_order_with_both_lines(engine):
    b = fresh(engine)
    _two_low(b, "Elm Bearing Foundry")
    card = propose(b)
    assert rows(card) == [
        ("Delivery date", "20 Nov 2026"),
        ("Supplier", "Elm Bearing Foundry"), ("Warehouse", "Main Warehouse"),
        ("Gizmo", "90 x 60.00 = 5,400.00"), ("Widget", "50 x 20.00 = 1,000.00"),
        ("Total", "6,400.00 USD")]
    assert card.card["needs"] == {"amount": "6400.00"}
    out = approve(b, card)
    assert out.data == {"numbers": ["PO-2026-00001"], "count": 1}
    assert orders(b)[0]["lines"] == [("Gizmo", Decimal("90"), Decimal("60.00")),
                                     ("Widget", Decimal("50"), Decimal("20.00"))]


def test_a_proposal_with_no_supplier_is_shown_and_not_ordered(engine):
    b = fresh(engine)
    _two_low(b, None)
    card = propose(b)
    assert rows(card) == [
        ("Delivery date", "20 Nov 2026"),
        ("Supplier", "Elm Bearing Foundry"), ("Warehouse", "Main Warehouse"),
        ("Widget", "50 x 20.00 = 1,000.00"), ("Total", "1,000.00 USD"),
        ("Gizmo", f"90 unit suggested in Main Warehouse; {BY_HAND}")]
    assert ("Gizmo", ["90"]) in figures(card)
    assert card.card["needs"] == {"amount": "1000.00"}
    out = approve(b, card)
    assert out.data == {"numbers": ["PO-2026-00001"], "count": 1}
    assert [o["lines"] for o in orders(b)] == [[("Widget", Decimal("50"), Decimal("20.00"))]]


def test_the_items_field_orders_only_the_named_items(engine):
    b = fresh(engine)
    _two_low(b, "Elm Bearing Foundry")
    card = propose(b, items=["widget"])
    assert ("Widget", "50 x 20.00 = 1,000.00") in rows(card)
    assert not [row for row in rows(card) if row[0] == "Gizmo"]
    out = approve(b, card)
    assert out.data == {"numbers": ["PO-2026-00001"], "count": 1}
    assert [o["lines"] for o in orders(b)] == [[("Widget", Decimal("50"), Decimal("20.00"))]]
