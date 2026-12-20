"""Each quantity action in a warehouse whose bins hold the item: a write-off from a bin, a count of a bin, goods put
away at receipt and a move between bins of two warehouses. A line that takes goods out or counts them names the
bin, else it is refused naming the bins that hold stock; the named bin's quantity follows the entry in the same
commit, and the warehouse total stays the head's.

The worked example: 100 widgets at 12.00 in Main Warehouse, 60 of them put into bin A-01, 40 unassigned.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from rule_books import (approved, binned, card, figures, fresh, line_bins, lines, places, put, receipt, refused,
                        supplier)

D = Decimal


@pytest.fixture
def b(engine):
    books = fresh(engine)
    binned(books, "A-01", "A-02")
    put(books, "Widget", "60", "A-01")
    return books


def test_a_write_off_without_its_bin_is_refused_naming_the_bins(b):
    no = refused(b, "write_off_stock", {"item": "Widget", "quantity": "5", "warehouse": "Main Warehouse"})
    assert no.code == "bin_required"
    assert str(no) == "Widget is kept in bins of Main Warehouse: A-01 (60 unit). Name the bin on the line."
    assert no.data == {"field": "bin", "item": "Widget", "warehouse": "Main Warehouse", "bins": ["A-01"]}
    assert no.options == []


def test_a_write_off_from_a_bin_lowers_the_bin_with_the_head(b):
    shown = card(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse", bin="a-01")
    assert lines(shown, "Widget @ A-01") == [
        ["Widget @ A-01", "5 unit from bin A-01 of Main Warehouse (60 in the bin, 100 on hand)"]]
    _, out = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse", bin="A-01")
    assert out.text.startswith("Wrote off 5 unit of Widget from bin A-01 of Main Warehouse: 60.00 USD at book cost")
    assert b.head("Widget", "Main Warehouse") == (D("95"), D("1140.00"))
    assert places(b, "Widget") == {"A-01": D("55"), "A-02": D("0"), "unassigned": D("40")}
    assert line_bins(b, out.data["number"]) == [(1, "A-01")]
    b.verify()


def test_a_write_off_above_what_the_bin_holds_is_refused(b):
    no = refused(b, "write_off_stock", {"item": "Widget", "quantity": "70", "warehouse": "Main Warehouse",
                                        "bin": "A-01"})
    assert no.code == "bin_short"
    assert str(no) == "Only 60 unit of Widget are in bin A-01 in Main Warehouse; 70 were asked."


def test_an_unknown_bin_is_refused_with_the_warehouse_codes(b):
    no = refused(b, "write_off_stock", {"item": "Widget", "quantity": "5", "warehouse": "Main Warehouse",
                                        "bin": "Z-9"})
    assert no.code == "bin_unknown"
    assert no.options == ["A-01", "A-02"]
    assert no.data["field"] == "bin"


def test_a_count_of_a_bin_counts_what_the_bin_holds(b):
    no = refused(b, "record_stock_count", {"lines": [{"item": "Widget", "warehouse": "Main Warehouse",
                                                      "counted": "58"}]})
    assert (no.code, no.data["field"], no.data["bins"]) == ("bin_required", "lines.0.bin", ["A-01"])
    shown, out = approved(b, "record_stock_count",
                          lines=[{"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "58"}])
    [(label, text)] = lines(shown, "Widget @ A-01")
    assert text.startswith("bin A-01 of Main Warehouse: books 60, counted 58, difference -2 unit, value 24.00 USD")
    assert b.head("Widget", "Main Warehouse") == (D("98"), D("1176.00"))
    assert places(b, "Widget") == {"A-01": D("58"), "A-02": D("0"), "unassigned": D("40")}
    assert line_bins(b, out.data["number"]) == [(1, "A-01")]

    approved(b, "record_stock_count",
             lines=[{"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-02", "counted": "3"}])
    assert b.head("Widget", "Main Warehouse") == (D("101"), D("1212.00"))
    assert places(b, "Widget") == {"A-01": D("58"), "A-02": D("3"), "unassigned": D("40")}
    b.verify()


def test_a_count_takes_each_bin_of_an_item_on_its_own_line(b):
    no = refused(b, "record_stock_count", {"lines": [
        {"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "58"},
        {"item": "Widget", "warehouse": "Main Warehouse", "bin": "a-01", "counted": "1"}]})
    assert no.code == "count_duplicate"
    assert str(no) == "Widget in bin A-01 of Main Warehouse appears twice in that count; give one figure for it."
    _, out = approved(b, "record_stock_count", lines=[
        {"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "58"},
        {"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-02", "counted": "1"}])
    assert line_bins(b, out.data["number"]) == [(1, "A-01"), (2, "A-02")]
    # the loss of 2 at moving-average cost, the gain of 1 at the average before the count, 1200.00 / 100
    assert b.head("Widget", "Main Warehouse") == (D("99"), D("1188.00"))
    assert places(b, "Widget") == {"A-01": D("58"), "A-02": D("1"), "unassigned": D("40")}
    b.verify()


def test_goods_received_are_put_away_into_a_bin_or_stay_unassigned(b):
    supplier(b)
    shown, out = approved(b, "record_goods_received", **receipt(quantity="10", bin="A-01"))
    assert figures(shown)["Widget @ A-01"] == ["12.00", "120.00"]
    assert lines(shown, "Widget @ A-01") == [
        ["Widget @ A-01", "10 unit at 12.00 USD per unit; into bin A-01 of Main Warehouse (60 in the bin, 100 on "
                          "hand now): 120.00 USD"]]
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D("70"), "A-02": D("0"), "unassigned": D("40")}

    shown, _ = approved(b, "record_goods_received", **receipt(quantity="5"))
    assert figures(shown)["Widget"] == ["12.00", "60.00"]
    assert places(b, "Widget") == {"A-01": D("70"), "A-02": D("0"), "unassigned": D("45")}
    b.verify()


def test_goods_go_into_an_active_bin_only(b):
    approved(b, "rename_bin", warehouse="Main Warehouse", bin="A-02", active=False)
    supplier(b)
    no = refused(b, "record_goods_received", receipt(quantity="10", bin="A-02"))
    assert (no.code, no.data["field"]) == ("bin_inactive", "lines.0.bin")


def test_a_move_between_bins_of_two_warehouses(b):
    b.warehouse("Shop", b.stock_account("1132", "Shop Stock"))
    binned(b, "S-01", warehouse="Shop")
    no = refused(b, "move_stock", {"source": "Main Warehouse", "target": "Shop",
                                   "lines": [{"item": "Widget", "quantity": "20", "to_bin": "S-01"}]})
    assert (no.code, no.data["field"]) == ("bin_required", "lines.0.from_bin")
    shown, _ = approved(b, "move_stock", source="Main Warehouse", target="Shop",
                        lines=[{"item": "Widget", "quantity": "20", "from_bin": "A-01", "to_bin": "S-01"}])
    assert figures(shown) == {"Widget": ["20", "240.00"], "Widget @ A-01": ["40"], "Widget @ S-01": ["20"],
                              "Total": ["240.00"]}
    assert lines(shown, "Widget @ A-01", "Widget @ S-01") == [
        ["Widget @ A-01", "20 unit out of bin A-01 of Main Warehouse: 40 unit there after the move"],
        ["Widget @ S-01", "20 unit into bin S-01 of Shop: 20 unit there after the move"]]
    assert b.head("Widget", "Main Warehouse") == (D("80"), D("960.00"))
    assert b.head("Widget", "Shop") == (D("20"), D("240.00"))
    assert places(b, "Widget") == {"A-01": D("40"), "A-02": D("0"), "unassigned": D("40")}
    assert places(b, "Widget", "Shop") == {"S-01": D("20"), "unassigned": D("0")}

    approved(b, "move_stock", source="Main Warehouse", target="Shop",
             lines=[{"item": "Widget", "quantity": "5", "from_bin": "A-01"}])
    assert places(b, "Widget", "Shop") == {"S-01": D("20"), "unassigned": D("5")}
    assert places(b, "Widget") == {"A-01": D("35"), "A-02": D("0"), "unassigned": D("40")}
    b.verify()


def test_two_lines_of_a_move_cannot_take_more_than_the_bin_holds(b):
    b.warehouse("Shop", b.stock_account("1132", "Shop Stock"))
    no = refused(b, "move_stock", {"source": "Main Warehouse", "target": "Shop", "lines": [
        {"item": "Widget", "quantity": "40", "from_bin": "A-01"},
        {"item": "Widget", "quantity": "30", "from_bin": "A-01"}]})
    assert no.code == "bin_short"
