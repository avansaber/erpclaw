"""Nothing to order: no proposal, no proposal with a supplier, a named item or warehouse without one."""
from __future__ import annotations

from proposal_order_books import DELIVERY, NAME, fresh, order_count, refused, sell, set_level


def test_no_proposal_is_nothing_to_order(engine):
    b = fresh(engine)
    hit = refused(b, NAME, {"delivery_date": DELIVERY})
    assert (hit.code, str(hit)) == (
        "nothing_to_order", "No items sit at or under their reorder level, so there is nothing to order.")
    set_level(b, item="Widget", level="20", quantity="50", supplier="Elm Bearing Foundry")
    assert refused(b, NAME, {"delivery_date": DELIVERY}).code == "nothing_to_order"
    assert order_count(b) == 0


def test_proposals_with_no_supplier_are_nothing_to_order(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="50")
    sell(b, "Widget", "85", "20.00")
    hit = refused(b, NAME, {"delivery_date": DELIVERY})
    assert hit.code == "nothing_to_order"
    assert "order Widget by hand" in str(hit)
    assert order_count(b) == 0


def test_a_named_item_or_warehouse_without_a_proposal(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="50", supplier="Elm Bearing Foundry")
    sell(b, "Widget", "85", "20.00")
    hit = refused(b, NAME, {"delivery_date": DELIVERY, "items": ["Widget", "Gizmo"]})
    assert (hit.code, hit.data["field"]) == ("nothing_to_order", "items.1")
    assert refused(b, NAME, {"delivery_date": DELIVERY, "items": ["Sprocket"]}).code == "item_unknown"
    hit = refused(b, NAME, {"delivery_date": DELIVERY, "warehouse": "East Store"})
    assert (hit.code, hit.data["field"]) == ("nothing_to_order", "warehouse")
    assert str(hit) == ("No proposal is for a warehouse called 'East Store'. "
                        "The proposals are for: Main Warehouse.")
    assert order_count(b) == 0
