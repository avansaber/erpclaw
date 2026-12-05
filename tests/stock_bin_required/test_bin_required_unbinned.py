"""A warehouse with no bins works as it always did: a write-off, a count, a move and a receipt name no bin, show no
bin on their cards and write no bin quantity; a bin named there is unknown. A warehouse whose bins hold none of the
item works the same way. And the bin quantities follow each entry in the same commit: a card whose bin moved since
it was shown saves nothing, and a line that bins came to hold since its card was shown is refused at approval.

The worked example: 100 widgets at 12.00 in Main Warehouse.
"""
from __future__ import annotations

from decimal import Decimal

from rule_books import (approved, binned, card, fresh, line_bins, lines, not_committed, places, put, receipt, refused,
                        supplier)

from erpclaw_stock.pass_through import FIELDS, refuse_unfilled

D = Decimal


def test_a_warehouse_with_no_bins_works_as_before(engine):
    b = fresh(engine)
    shown, out = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse")
    assert lines(shown, "Widget") == [["Widget", "5 unit from Main Warehouse (100 on hand)"]]
    assert out.text.startswith("Wrote off 5 unit of Widget from Main Warehouse: 60.00 USD at book cost")
    assert line_bins(b, out.data["number"]) == [(1, None)]

    shown, out = approved(b, "record_stock_count",
                          lines=[{"item": "Widget", "warehouse": "Main Warehouse", "counted": "94"}])
    [(_, text)] = lines(shown, "Widget")
    assert text.startswith("Main Warehouse: books 95, counted 94, difference -1 unit")
    assert line_bins(b, out.data["number"]) == [(1, None)]

    b.warehouse("Shop", b.stock_account("1132", "Shop Stock"))
    shown, _ = approved(b, "move_stock", source="Main Warehouse", target="Shop",
                        lines=[{"item": "Widget", "quantity": "10"}])
    assert [label for label, _ in shown.card["lines"] if "@" in label] == []

    supplier(b)
    shown, _ = approved(b, "record_goods_received", **receipt(quantity="6"))
    assert lines(shown, "Widget") == [
        ["Widget", "6 unit at 12.00 USD per unit; into Main Warehouse (84 on hand now): 72.00 USD"]]

    assert b.head("Widget", "Main Warehouse") == (D("90"), D("1080.00"))
    assert places(b, "Widget") == {"unassigned": D("90")}
    assert places(b, "Widget", "Shop") == {"unassigned": D("10")}
    no = refused(b, "write_off_stock", {"item": "Widget", "quantity": "1", "warehouse": "Main Warehouse",
                                        "bin": "A-01"})
    assert (no.code, str(no)) == ("bin_unknown", "Main Warehouse has no bin A-01. It has no bins yet.")
    b.verify()


def test_bins_that_hold_none_of_the_item_need_no_bin(engine):
    b = fresh(engine)
    binned(b, "A-01")
    shown, _ = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse")
    assert lines(shown, "Widget") == [["Widget", "5 unit from Main Warehouse (100 on hand)"]]
    approved(b, "record_stock_count", lines=[{"item": "Widget", "warehouse": "Main Warehouse", "counted": "93"}])
    assert places(b, "Widget") == {"A-01": D("0"), "unassigned": D("93")}


def test_a_card_whose_bin_moved_since_it_was_shown_saves_nothing(engine):
    b = fresh(engine)
    binned(b, "A-01")
    put(b, "Widget", "60", "A-01")
    shown = card(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse", bin="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", from_bin="A-01")
    not_committed(b, shown)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("50"), "unassigned": D("50")}


def test_a_line_that_bins_came_to_hold_is_refused_at_approval(engine):
    b = fresh(engine)
    binned(b, "A-01")
    shown = card(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse")
    put(b, "Widget", "60", "A-01")
    not_committed(b, shown)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("60"), "unassigned": D("40")}


def test_a_bin_is_read_by_stock_and_never_refused_as_a_pass_through_field():
    assert {"bin"}.isdisjoint(FIELDS)
    refuse_unfilled({"bin": "B-1"}, ())
    refuse_unfilled({"bin": "B-1"}, (), line=2)
