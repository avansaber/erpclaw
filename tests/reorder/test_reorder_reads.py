"""The proposal read: the suggested order with and without a maximum, the demand figures, and what moves
available."""
from __future__ import annotations

from erpclaw_core.declarations import ToolPlace
from erpclaw_core.plugins import REGISTRY, load_plugins

from reorder_books import amounts, fresh, proposals, set_level


def test_plain_and_top_up_suggestions(engine):
    b = fresh(engine)
    set_level(b, item="Gizmo", warehouse="Main Warehouse", level="100", quantity="20")
    set_level(b, item="Widget", warehouse="Main Warehouse", level="20", quantity="50")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Widget", "quantity": "85", "rate": "20.00"}])
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Gizmo", "quantity": "70", "rate": "60.00"}])
    found = proposals(b)
    assert found.data == {"count": 2}
    assert amounts(found) == [
        ("available", "Gizmo @ Main Warehouse", "30"),
        ("level", "Gizmo @ Main Warehouse", "100"),
        ("suggested", "Gizmo @ Main Warehouse", "90"),
        ("available", "Widget @ Main Warehouse", "15"),
        ("level", "Widget @ Main Warehouse", "20"),
        ("suggested", "Widget @ Main Warehouse", "50")]


def test_maximum_rounds_up_to_the_multiple(engine):
    b = fresh(engine)
    set_level(b, item="Gizmo", level="30", quantity="10", maximum="100", multiple="25")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Gizmo", "quantity": "72", "rate": "60.00"}])
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Gizmo @ Main Warehouse", "28"),
        ("level", "Gizmo @ Main Warehouse", "30"),
        ("suggested", "Gizmo @ Main Warehouse", "75")]


def test_demand_counts_a_write_off(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="95", quantity="40", demand_period=30)
    b.run("write_off_stock", item="Widget", quantity="2", warehouse="Main Warehouse",
          date="2026-10-25")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Widget", "quantity": "10", "rate": "20.00"}])
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "88"),
        ("level", "Widget @ Main Warehouse", "95"),
        ("suggested", "Widget @ Main Warehouse", "40"),
        ("daily_demand", "Widget @ Main Warehouse", "0.4"),
        ("days_cover", "Widget @ Main Warehouse", "220")]


def test_the_window_holds_its_whole_days(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="99", quantity="40", demand_period=3)
    for day, quantity in (("2026-10-23", "1"), ("2026-10-24", "2")):
        _, out = b.run("write_off_stock", item="Widget", quantity=quantity, warehouse="Main Warehouse",
                       date=day)
        assert out.status == "committed", (out.status, out.text)
    found = proposals(b)  # as of 26 Oct: the window is the 24th, 25th and 26th, so the 23rd falls out
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "97"),
        ("level", "Widget @ Main Warehouse", "99"),
        ("suggested", "Widget @ Main Warehouse", "40"),
        ("daily_demand", "Widget @ Main Warehouse", "0.6667"),
        ("days_cover", "Widget @ Main Warehouse", "145")]


def test_returns_do_not_subtract_demand(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="95", quantity="40", demand_period=30)
    _, made = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "10", "rate": "20.00"}])
    b.run("create_credit_note", invoice=made.data["number"],
          items=[{"item": "Widget", "quantity": "4"}])
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "94"),
        ("level", "Widget @ Main Warehouse", "95"),
        ("suggested", "Widget @ Main Warehouse", "40"),
        ("daily_demand", "Widget @ Main Warehouse", "0.3333"),
        ("days_cover", "Widget @ Main Warehouse", "282")]


def test_a_reservation_lowers_available(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="95", quantity="50")
    assert proposals(b).data == {"count": 0}
    b.run("reserve_stock", item="Widget", quantity="40", purpose="Job 12")
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Widget @ Main Warehouse", "60"),
        ("level", "Widget @ Main Warehouse", "95"),
        ("suggested", "Widget @ Main Warehouse", "50")]


def test_open_inflow_covers_the_gap(engine):
    b = fresh(engine)
    set_level(b, item="Gizmo", level="100", quantity="20")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Gizmo", "quantity": "85", "rate": "60.00"}])
    assert amounts(proposals(b))[2] == ("suggested", "Gizmo @ Main Warehouse", "105")
    b.run("create_purchase_order", supplier="Elm Bearing Foundry", delivery_date="2026-11-20",
          lines=[{"item": "Gizmo", "quantity": "60", "rate": "40.00"}])
    found = proposals(b)
    assert found.data == {"count": 1}
    assert amounts(found) == [
        ("available", "Gizmo @ Main Warehouse", "75"),
        ("level", "Gizmo @ Main Warehouse", "100"),
        ("suggested", "Gizmo @ Main Warehouse", "45")]


def test_quiet_books_propose_nothing(engine):
    b = fresh(engine)
    assert proposals(b).data == {"count": 0}
    assert proposals(b).text == "No items sit at or under their reorder level."
    set_level(b, item="Widget", level="20", quantity="50")
    assert proposals(b).data == {"count": 0}


def test_the_tools_sit_in_the_reorder_area():
    load_plugins()
    places = REGISTRY.plugins["purchases"].manifest.tool_areas
    assert places["set_reorder_level"] == ToolPlace(area="reorder", place=10)
    assert places["list_reorder_proposals"] == ToolPlace(area="reorder", place=20)
