"""A count sheet in a warehouse whose bin holds the item: a line without the bin is refused, naming the bins that hold
stock; a line with it counts that bin and posts the difference at book cost.

The worked example: 50 gizmos received from Elm Bearing Foundry at 40.00 into Main Warehouse beside three other
items, all 50 put into bin B-01, a count of the warehouse planned, then 48 gizmos counted in B-01. The plan froze the
gizmos in B-01; the count sheet's line counts that bin.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from rule_books import Books, approved, card, figures, line_bins, places, put, refused, supplier
from conftest import file_books


D = Decimal
TODAY = "2026-11-15"


@pytest.fixture
def counted(engine, monkeypatch):
    """Main Warehouse with three items on hand, 50 gizmos received and put into B-01, and its count planned."""
    engine = file_books(engine)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    b = Books(engine, "Bin Count Co")
    b.warehouse("Main Warehouse", default=True)
    for name, rate, qty, cost in (("Circuit Board", "45.00", "40", "30.00"), ("Copper Wire", "25.00", "60", "18.00"),
                                  ("Motor Housing Unit", "90.00", "12", "66.00")):
        b.item(name, rate)
        b.receive(name, "Main Warehouse", qty, cost, date(2026, 11, 1))
    b.item("Gizmo", "60.00")
    supplier(b)
    approved(b, "record_goods_received", supplier="Elm Bearing Foundry", settlement="still_owed",
             warehouse="Main Warehouse", lines=[{"item": "Gizmo", "quantity": "50", "rate": "40.00"}])
    approved(b, "add_bin", warehouse="Main Warehouse", code="B-01")
    put(b, "Gizmo", "50", "B-01")
    shown, out = approved(b, "plan_stock_count", warehouse="Main Warehouse")
    assert figures(shown) == {"Circuit Board": ["40", "1200.00"], "Copper Wire": ["60", "1080.00"],
                              "Gizmo @ B-01": ["50", "2000.00"], "Motor Housing Unit": ["12", "792.00"],
                              "Total": ["5072.00"]}
    return b, out.data["number"]


def test_a_sheet_line_without_its_bin_is_refused_naming_the_bin(counted):
    b, plan = counted
    no = refused(b, "record_count_sheet", {"plan": plan, "lines": [{"item": "Gizmo", "quantity": "50"}]})
    assert no.code == "bin_required"
    assert "B-01" in str(no)
    assert str(no) == "Gizmo is kept in bins of Main Warehouse: B-01 (50 unit). Name the bin on the line."
    assert no.options == [] and "choices" not in no.data  # the door shows no choices
    assert no.data == {"field": "lines.0.bin", "item": "Gizmo", "warehouse": "Main Warehouse", "bins": ["B-01"]}
    assert b.head("Gizmo", "Main Warehouse") == (D("50"), D("2000.00"))


def test_a_sheet_line_with_its_bin_counts_the_bin_and_posts_the_difference(counted):
    b, plan = counted
    shown = card(b, "record_count_sheet", plan=plan, lines=[{"item": "Gizmo", "bin": "B-01", "quantity": "48"}])
    assert figures(shown) == {"Gizmo @ B-01": ["50", "48", "-2", "80.00"], "Difference Gizmo @ B-01": ["80.00"],
                              "Total adjustment": ["-80.00"]}
    assert shown.card["warnings"] == ["3 lines not counted: Circuit Board, Copper Wire and Motor Housing Unit."]
    assert shown.card["filled_in"] == [{"field": "date", "value": TODAY, "why": "today",
                                        "text": f"{TODAY}: you did not send date, so today is used."}]
    _, out = approved(b, "record_count_sheet", plan=plan, lines=[{"item": "Gizmo", "bin": "B-01", "quantity": "48"}])
    assert out.data["plan"] == plan
    assert b.posting("stock_count", out.data["voucher_id"]) == [("1300", None, D("0.00"), D("80.00")),
                                                                ("5200", None, D("80.00"), D("0.00"))]
    assert b.head("Gizmo", "Main Warehouse") == (D("48"), D("1920.00"))
    assert places(b, "Gizmo") == {"B-01": D("48"), "unassigned": D("0")}
    assert line_bins(b, out.data["number"]) == [(1, "B-01")]
    b.verify()


def test_a_bin_found_fuller_takes_the_gain_from_the_count(counted):
    b, plan = counted
    shown, out = approved(b, "record_count_sheet", plan=plan,
                          lines=[{"item": "Gizmo", "bin": "B-01", "quantity": "51"}])
    assert figures(shown)["Gizmo @ B-01"] == ["50", "51", "1", "40.00"]
    assert b.head("Gizmo", "Main Warehouse") == (D("51"), D("2040.00"))
    assert places(b, "Gizmo") == {"B-01": D("51"), "unassigned": D("0")}


def test_an_item_no_bin_holds_is_counted_by_its_warehouse(counted):
    b, plan = counted
    shown, out = approved(b, "record_count_sheet", plan=plan, lines=[{"item": "Copper Wire", "quantity": "59"}])
    assert figures(shown)["Copper Wire"] == ["60", "59", "-1", "18.00"]
    assert line_bins(b, out.data["number"]) == [(1, None)]
    assert places(b, "Copper Wire") == {"B-01": D("0"), "unassigned": D("59")}
