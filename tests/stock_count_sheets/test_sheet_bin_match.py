"""Count sheets in a warehouse with bins, every step through the door: each sheet line counts one place and matches the
plan line of its place, a plan figure for the whole warehouse is never counted into one place, and a gain is valued
at the average cost before the count, in any line order.

    a plan made while bins hold the item     one line per bin that holds it, one for the stock outside bins
    a lot-tracked item                       one line per lot for the whole warehouse; the named bin takes the difference
    a serial-tracked item                    one line per place; a difference is refused
    two bins of one item on one sheet        each posts against its own place
    one figure for the whole warehouse       counted into one place while others hold the item: refused
    a gain                                   at the average before the count, never the running figures
"""
from __future__ import annotations

from bin_count_books import D, HOME, binned, books, figures, item, ledger, put, received

WIDGET_IN_A01_TWICE = "Widget in bin A-01 appears twice in that count sheet; give one figure for it."
BOLT_TWICE = ("Bolt lot L1 appears twice in that count sheet; give one figure for it. A lot-tracked item is counted "
              "once per lot for the whole warehouse; the bin on the line takes the difference.")
PUMP_SERIAL = "Pump is tracked by serial number: write off or receive each serial number instead."


def test_two_bins_count_together(engine, monkeypatch):
    """Tests 5 and 7: count by place. Widget (moving average) 100 at 12.00 with 60 in A-01; Bolt (FIFO, by
    lot) lot L1 100 at 5.00 with 60 in A-01 and 40 in B-02; Pump (by serial) 3 at 200.00 with 2 in A-01."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    item(b, "Bolt", "fifo", lot_tracked=True, lot_required_on="receipt")
    item(b, "Pump", serial_tracked=True)
    received(b, {"item": "Widget", "quantity": "100", "rate": "12.00"},
             {"item": "Bolt", "quantity": "100", "rate": "5.00", "lot": "L1"},
             {"item": "Pump", "quantity": "3", "rate": "200.00", "first_serial": "P-101", "serial_count": 3})
    binned(b, "A-01", "B-02")
    put(b, "Widget", "60", "A-01")
    put(b, "Bolt", "60", "A-01")
    put(b, "Bolt", "40", "B-02")
    put(b, "Pump", "2", "A-01")

    # the plan: one line for each place of an item, a lot for the whole warehouse
    shown, posted = b.post("plan_stock_count", warehouse=HOME)
    assert figures(shown) == {"Bolt lot L1": ["100", "500.00"], "Pump @ A-01": ["2", "400.00"],
                              "Pump @ unassigned": ["1", "200.00"], "Widget @ A-01": ["60", "720.00"],
                              "Widget @ unassigned": ["40", "480.00"], "Total": ["2300.00"]}
    plan = posted["data"]["number"]

    # a lot is counted once for the warehouse, a place once, and a serial item never differs
    no = b.refused("record_count_sheet", plan=plan, lines=[
        {"item": "Bolt", "lot": "L1", "bin": "A-01", "quantity": "55"},
        {"item": "Bolt", "lot": "L1", "bin": "B-02", "quantity": "40"}])
    assert (no["code"], no["text"]) == ("count_duplicate", BOLT_TWICE)
    no = b.refused("record_count_sheet", plan=plan, lines=[
        {"item": "Widget", "bin": "A-01", "quantity": "55"}, {"item": "Widget", "bin": "a-01", "quantity": "60"}])
    assert (no["code"], no["text"]) == ("count_duplicate", WIDGET_IN_A01_TWICE)
    no = b.refused("record_count_sheet", plan=plan, lines=[{"item": "Pump", "bin": "A-01", "quantity": "1"}])
    assert (no["code"], no["text"], no["field"]) == ("serial_count_unsupported", PUMP_SERIAL, "lines.0.quantity")
    assert b.places("Widget") == {"A-01": D("60"), "B-02": D("0"), "unassigned": D("40")}

    # two places of one item post together, each against its own books
    shown = b.card("record_count_sheet", plan=plan, lines=[
        {"item": "Widget", "bin": "A-01", "quantity": "55"}, {"item": "Widget", "bin": "unassigned", "quantity": "40"},
        {"item": "Bolt", "lot": "L1", "bin": "A-01", "quantity": "95"},
        {"item": "Pump", "bin": "A-01", "quantity": "2"}, {"item": "Pump", "bin": "Unassigned", "quantity": "1"}])
    assert figures(shown) == {
        "Widget @ A-01": ["60", "55", "-5", "60.00"], "Widget @ unassigned": ["40", "40", "0"],
        "Bolt lot L1 @ A-01": ["100", "95", "-5", "25.00"], "Pump @ A-01": ["2", "2", "0"],
        "Pump @ unassigned": ["1", "1", "0"], "Difference Widget @ A-01": ["60.00"],
        "Difference Bolt lot L1 @ A-01": ["25.00"], "Total adjustment": ["-85.00"]}
    assert shown["warnings"] == []
    posted = b.approve(shown)
    assert sorted(ledger(posted)) == [("1300", "credit", "85.00"), ("5200", "debit", "85.00")]
    assert b.places("Widget") == {"A-01": D("55"), "B-02": D("0"), "unassigned": D("40")}
    assert b.places("Bolt") == {"A-01": D("55"), "B-02": D("40"), "unassigned": D("0")}
    assert b.places("Pump") == {"A-01": D("2"), "B-02": D("0"), "unassigned": D("1")}
    assert b.head("Widget") == (D("95"), D("1140.00"))
    assert b.head("Bolt") == (D("95"), D("475.00"))


def test_gain_value_keeps_line_order_out(engine, monkeypatch):
    """Test 6: every gain is valued at the item's average cost before the count. Gadget (moving average)
    received 2 at 3.00 and 1 at 4.00, so 3 at 10.00, with 2 in A-01 and 1 in B-02."""
    b = books(engine, monkeypatch)
    item(b, "Gadget")
    received(b, {"item": "Gadget", "quantity": "2", "rate": "3.00"})
    received(b, {"item": "Gadget", "quantity": "1", "rate": "4.00"})
    binned(b, "A-01", "B-02")
    put(b, "Gadget", "2", "A-01")
    put(b, "Gadget", "1", "B-02")

    # a unit found in the other bin: the same values in either order (the running figures would value the gain at
    # 3.34 after the loss, 6.67 / 2)
    a01 = {"item": "Gadget", "warehouse": HOME, "bin": "A-01", "counted": "1"}
    b02 = {"item": "Gadget", "warehouse": HOME, "bin": "B-02", "counted": "2"}
    first = b.card("record_stock_count", lines=[a01, b02])
    second = b.card("record_stock_count", lines=[b02, a01])
    assert figures(first)["Gadget @ A-01"] == figures(second)["Gadget @ A-01"] == ["3.33"]
    assert figures(first)["Gadget @ B-02"] == figures(second)["Gadget @ B-02"] == ["3.33"]
    b.approve(first)
    assert b.head("Gadget") == (D("3"), D("10.00"))
    assert b.places("Gadget") == {"A-01": D("1"), "B-02": D("2"), "unassigned": D("0")}

    # a sheet: two gains in either order, one in a bin the plan has no line for; a plan line left out is named
    _, posted = b.post("plan_stock_count", warehouse=HOME)
    plan = posted["data"]["number"]
    binned(b, "C-03")
    b02 = {"item": "Gadget", "bin": "B-02", "quantity": "4"}
    c03 = {"item": "Gadget", "bin": "C-03", "quantity": "7"}
    first = b.card("record_count_sheet", plan=plan, lines=[b02, c03])
    second = b.card("record_count_sheet", plan=plan, lines=[c03, b02])
    # 10.00 x 2 / 3 and 10.00 x 7 / 3; the running figures would value the later gain at 23.34 (16.67 x 7 / 5)
    for shown in (first, second):
        found = figures(shown)
        assert found["Difference Gadget @ B-02"] == ["6.67"]
        assert found["Difference Gadget @ C-03"] == ["23.33"]
        assert found["Total adjustment"] == ["30.00"]
        assert shown["warnings"] == ["1 line not counted: Gadget @ A-01."]
    b.approve(second)
    assert b.head("Gadget") == (D("12"), D("40.00"))
    assert b.places("Gadget") == {"A-01": D("1"), "B-02": D("4"), "C-03": D("7"), "unassigned": D("0")}

    # a warehouse that holds none: the gain needs its own rate
    b.post("add_warehouse", name="East Store")
    binned(b, "E-01", warehouse="East Store")
    b.post("add_item", name="Spanner", price="9.00", unit="each", kind="stock", warehouse="East Store")
    line = {"item": "Spanner", "warehouse": "East Store", "bin": "E-01", "counted": "4"}
    no = b.refused("record_stock_count", lines=[line])
    assert (no["code"], no["field"]) == ("rate_missing", "lines.0.rate")
    assert no["text"] == ("East Store holds no Spanner on the books, so there is no cost to value the 4 found at. "
                          "What did you pay for them per Spanner?")
    shown, _ = b.post("record_stock_count", lines=[{**line, "rate": "7.50"}])
    assert figures(shown)["Spanner @ E-01"] == ["30.00", "7.50"]
    assert b.head("Spanner", "East Store") == (D("4"), D("30.00"))
    assert b.places("Spanner", "East Store") == {"E-01": D("4"), "unassigned": D("0")}


def test_whole_warehouse_into_one_bin_is_refused(engine, monkeypatch):
    """Test 4: a plan made while no bin held Widget has one figure for the whole warehouse; 60 then go into
    A-01. That figure counted into A-01 would post a false gain of 40, so the count sheet counts every place, or is
    refused."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    received(b, {"item": "Widget", "quantity": "100", "rate": "12.00"})
    binned(b, "A-01")
    shown, posted = b.post("plan_stock_count", warehouse=HOME)
    assert figures(shown) == {"Widget": ["100", "1200.00"], "Total": ["1200.00"]}
    plan = posted["data"]["number"]
    put(b, "Widget", "60", "A-01")
    lines_before = b.ledger_lines()

    no = b.refused("record_count_sheet", plan=plan, lines=[{"item": "Widget", "bin": "A-01", "quantity": "100"}])
    assert (no["code"], no["field"]) == ("count_whole_warehouse", "lines.0.bin")
    assert no["text"] == (f"Plan {plan} has one figure for Widget in all of Main Warehouse: 100 each. Widget is now "
                          "in bin A-01 (60) and outside bins (40). Count each of these places on its own line of "
                          "this sheet.")
    no = b.refused("record_count_sheet", plan=plan, lines=[{"item": "Widget", "bin": "unassigned", "quantity": "40"}])
    assert no["code"] == "count_whole_warehouse"
    assert b.ledger_lines() == lines_before
    assert b.head("Widget") == (D("100"), D("1200.00"))

    shown, posted = b.post("record_count_sheet", plan=plan, lines=[
        {"item": "Widget", "bin": "A-01", "quantity": "58"}, {"item": "Widget", "bin": "unassigned", "quantity": "40"}])
    assert figures(shown) == {"Widget @ A-01": ["60", "58", "-2", "24.00"], "Widget @ unassigned": ["40", "40", "0"],
                              "Difference Widget @ A-01": ["24.00"], "Total adjustment": ["-24.00"]}
    assert shown["warnings"] == []
    assert sorted(ledger(posted)) == [("1300", "credit", "24.00"), ("5200", "debit", "24.00")]
    assert b.places("Widget") == {"A-01": D("58"), "unassigned": D("40")}
    no = b.refused("record_count_sheet", plan=plan, lines=[{"item": "Widget", "bin": "A-01", "quantity": "58"}])
    assert no["code"] == "count_already_entered"
