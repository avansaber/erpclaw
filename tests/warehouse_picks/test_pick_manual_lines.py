"""Lines the owner names: each line's bin, item, quantity and lot are checked, and the card shows them as named. Without
lines, code takes the bins in code order.
"""
from __future__ import annotations

import pytest

from pick_books import amounts, approved, figures, fresh, order, pick, read, refused


@pytest.fixture
def two_bins(engine):
    """60 widgets in bin A-01 and 40 in A-02, and an order of 80."""
    b = fresh(engine)
    for code, qty in (("A-01", "60"), ("A-02", "40")):
        approved(b, "add_bin", warehouse="Main Warehouse", code=code)
        approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity=qty, to_bin=code)
    return b, order(b, "Acme Corporation", ("Widget", "80"))


def test_the_auto_pick_takes_the_bins_in_code_order(two_bins):
    b, number = two_bins
    shown, _ = pick(b, number)
    assert figures(shown) == {"60 x Widget from A-01": ["60"], "20 x Widget from A-02": ["20"],
                              "Free after Widget": ["20"]}


def test_named_lines_are_picked_as_named(two_bins):
    b, number = two_bins
    shown, out = pick(b, number, lines=[{"item": "Widget", "quantity": "30", "bin": "a-02"},
                                        {"item": "widgets", "quantity": "20", "bin": "A-01"}])
    assert figures(shown) == {"30 x Widget from A-02": ["30"], "20 x Widget from A-01": ["20"],
                              "Free after Widget": ["50"]}
    assert amounts(read(b, "get_pick_list", pick=out.data["number"])) == [
        ("to_pick", "Widget | A-02", "30"), ("picked", "Widget | A-02", "0"),
        ("to_pick", "Widget | A-01", "20"), ("picked", "Widget | A-01", "0")]
    # the 30 still to pick on the order go on a second list, from what the first does not hold
    shown, _ = pick(b, number)
    assert figures(shown) == {"30 x Widget from A-01": ["30"], "Free after Widget": ["20"]}


@pytest.mark.parametrize("line, code, says", [
    ({"item": "Widget", "quantity": "50", "bin": "A-02"}, "pick_short", ["A-02", "40", "50"]),
    ({"item": "Widget", "quantity": "5", "bin": "B-09"}, "bin_unknown", ["B-09"]),
    ({"item": "Widget", "quantity": "90"}, "pick_over_order", ["80", "90"]),
    ({"item": "Gizmo", "quantity": "1"}, "item_not_on_order", ["Gizmo"]),
    ({"item": "Widget", "quantity": "5", "lot": "L-1"}, "lot_not_tracked", ["L-1"]),
])
def test_each_named_line_is_checked(two_bins, line, code, says):
    b, number = two_bins
    b.item("Gizmo", "60.00")
    got = refused(b, "make_pick_list", {"order": number, "lines": [line]})
    assert got.code == code
    assert all(word in got.args[0] for word in says), got.args[0]


def test_two_lines_on_one_bin_count_together(two_bins):
    b, number = two_bins
    got = refused(b, "make_pick_list", {"order": number, "lines": [
        {"item": "Widget", "quantity": "30", "bin": "A-02"}, {"item": "Widget", "quantity": "20", "bin": "A-02"}]})
    assert got.code == "pick_short" and "10" in got.args[0]
