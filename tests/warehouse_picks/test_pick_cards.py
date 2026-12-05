"""The pick cards of the worked examples: a bin holds the widgets, or no bin does; the card names each line with its
quantity and the free stock after, fills in the default warehouse, and posts nothing. The read shows the list open
with nothing picked yet.
"""
from __future__ import annotations

import pytest

from pick_books import DAY, amounts, approved, figures, fresh, ledger_lines, lines, order, pick, read, refused

NOTHING = "Nothing posts to the books: picking moves no stock."
FILLED = [{"field": "warehouse", "value": "Main Warehouse", "why": "default",
           "text": "Main Warehouse: you did not name a warehouse, so the pick list takes from the default "
                   "warehouse."}]


def test_the_picker_works_from_the_bin_that_holds_the_widgets(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="100", to_bin="A-01")
    number = order(b, "Acme Corporation", ("Widget", "50"))
    before = ledger_lines(b)

    shown, out = pick(b, number)
    assert figures(shown) == {"50 x Widget from A-01": ["50"], "Free after Widget": ["50"]}
    assert lines(shown, "Order", "Warehouse") == [["Order", "SO-2026-00001"], ["Warehouse", "Main Warehouse"]]
    assert shown.card["books"] == [NOTHING]
    assert shown.card["filled_in"] == FILLED
    assert out.data == {"number": "PK-2026-00001"}
    assert ledger_lines(b) == before

    got = read(b, "get_pick_list", pick="PK-2026-00001")
    assert got.data == {"number": "PK-2026-00001", "order": "SO-2026-00001", "status": "open",
                        "warehouse": "Main Warehouse"}
    assert amounts(got) == [("to_pick", "Widget | A-01", "50"), ("picked", "Widget | A-01", "0")]
    # picking moves no stock: the bin still holds every widget
    assert amounts(read(b, "get_bin_stock", item="Widget")) == [
        ("bin_qty", "Main Warehouse | A-01 | Widget", "100"), ("bin_value", "Main Warehouse | A-01 | Widget",
                                                               "1200.00")]


@pytest.mark.parametrize("on_hand, asked, free_after", [("100", "30", "70"), ("100", "10", "90"), ("20", "10", "10")])
def test_a_pick_from_stock_in_no_bin(engine, on_hand, asked, free_after):
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    b.receive("Gizmo", "Main Warehouse", on_hand, "40.00", DAY)
    number = order(b, "Acme Corporation", ("Gizmo", asked))

    shown, out = pick(b, number)
    assert figures(shown) == {f"{asked} x Gizmo": [asked], "Free after Gizmo": [free_after]}
    assert shown.card["filled_in"] == FILLED
    assert out.data == {"number": "PK-2026-00001"}
    got = read(b, "get_pick_list", pick="pk-2026-00001")
    assert got.data["status"] == "open"
    assert amounts(got) == [("to_pick", "Gizmo | unassigned", asked), ("picked", "Gizmo | unassigned", "0")]


def test_a_named_warehouse_is_not_filled_in(engine):
    b = fresh(engine)
    number = order(b, "Hooli", ("Widget", "5"))
    shown, _ = pick(b, number, warehouse="Main Warehouse")
    assert shown.card.get("filled_in", []) == []
    assert figures(shown) == {"5 x Widget": ["5"], "Free after Widget": ["95"]}


def test_a_service_line_is_not_picked(engine):
    b = fresh(engine)
    approved(b, "add_item", name="Fitting", price="50.00", kind="service")
    number = order(b, "Acme Corporation", ("Fitting", "1"), ("Widget", "4"))
    shown, _ = pick(b, number)
    assert figures(shown) == {"4 x Widget": ["4"], "Free after Widget": ["96"]}
    only = order(b, "Hooli", ("Fitting", "2"))
    assert refused(b, "make_pick_list", {"order": only}).code == "nothing_to_pick"
