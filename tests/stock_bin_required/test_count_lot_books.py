"""A count line that names a lot counts that lot in the warehouse: its books figure is what the lot holds there, and
the difference moves that lot only, at that lot's cost. Where bins hold the item the line still names its bin; the bin
holds the item, not the lot, so the named bin takes the difference.

The worked examples: Glass Jar, tracked by lot, kept by FIFO in Main Warehouse beside 100 Widget at 12.00. Lot B came
in first, 40 at 8.00, then lot A, 60 at 5.00, so a loss taken without the lot would come out of lot B at its cost.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from rule_books import approved, card, figures, fresh, places, put, refused, supplier

from erpclaw_core import masters
from erpclaw_stock.lots import lots_on_hand

D = Decimal
JAR = "Glass Jar"


def jar_books(engine, name: str, *received: tuple[str, str, str]):
    """The bin tests' books with Glass Jar added by card, lot-tracked and kept by FIFO, and each (lot, quantity,
    rate) received into Main Warehouse from the supplier, in order."""
    b = fresh(engine, name)
    supplier(b)
    approved(b, "add_item", name=JAR, price="9.00", kind="stock", valuation_method="fifo", lot_tracked=True)
    with b.engine.connect() as conn:
        b.ids[JAR] = masters.find_item(b.ctx(conn), JAR)["id"]
    for lot, qty, rate in received:
        approved(b, "record_goods_received", supplier="Elm Bearing Foundry", settlement="still_owed",
                 warehouse="Main Warehouse", lines=[{"item": JAR, "quantity": qty, "rate": rate, "lot": lot}])
    return b


def lots(b) -> dict[str, tuple[Decimal, Decimal]]:
    """What each lot of Glass Jar holds in Main Warehouse: (quantity, value) by lot number."""
    with b.engine.connect() as conn:
        hands = lots_on_hand(b.ctx(conn), b.ids[JAR], b.ids["Main Warehouse"])
    return {h.number: (h.qty, h.value) for h in hands}


def planned(b) -> str:
    """A count of Main Warehouse planned by card; its number."""
    _, out = approved(b, "plan_stock_count", warehouse="Main Warehouse")
    return out.data["number"]


@pytest.fixture
def two_lots(engine):
    """Lot B 40 at 8.00, then lot A 60 at 5.00, of Glass Jar in Main Warehouse, and no bins."""
    b = jar_books(engine, "Lot Count Co", ("B", "40", "8.00"), ("A", "60", "5.00"))
    assert lots(b) == {"A": (D("60"), D("300.00")), "B": (D("40"), D("320.00"))}
    assert b.head(JAR, "Main Warehouse") == (D("100"), D("620.00"))
    return b


def test_a_sheet_line_that_matches_its_lot_moves_nothing(two_lots):
    b = two_lots
    shown, out = approved(b, "record_count_sheet", plan=planned(b),
                          lines=[{"item": JAR, "lot": "A", "quantity": "60"}])
    assert figures(shown)[f"{JAR} lot A"] == ["60", "60", "0"]
    assert out.data["adjustments"] == 0
    assert b.posting("stock_count", out.data["voucher_id"]) == []
    assert b.head(JAR, "Main Warehouse") == (D("100"), D("620.00"))
    assert lots(b) == {"A": (D("60"), D("300.00")), "B": (D("40"), D("320.00"))}


def test_a_sheet_line_short_of_its_lot_takes_the_loss_from_that_lot_at_its_cost(two_lots):
    b = two_lots
    shown, out = approved(b, "record_count_sheet", plan=planned(b),
                          lines=[{"item": JAR, "lot": "A", "quantity": "55"}])
    assert figures(shown)[f"{JAR} lot A"] == ["60", "55", "-5", "25.00"]
    assert out.data["adjustments"] == 1
    assert b.posting("stock_count", out.data["voucher_id"]) == [("1131", None, D("0.00"), D("25.00")),
                                                                ("5200", None, D("25.00"), D("0.00"))]
    assert lots(b) == {"A": (D("55"), D("275.00")), "B": (D("40"), D("320.00"))}
    assert b.head(JAR, "Main Warehouse") == (D("95"), D("595.00"))
    b.verify()


@pytest.fixture
def binned_lots(engine):
    """Lot A 6 at 5.00 and lot B 4 at 8.00 of Glass Jar in Main Warehouse, all 10 put into bin B1."""
    b = jar_books(engine, "Lot Bin Co", ("A", "6", "5.00"), ("B", "4", "8.00"))
    approved(b, "add_bin", warehouse="Main Warehouse", code="B1")
    put(b, JAR, "10", "B1")
    assert places(b, JAR) == {"B1": D("10"), "unassigned": D("0")}
    assert lots(b) == {"A": (D("6"), D("30.00")), "B": (D("4"), D("32.00"))}
    return b


def test_a_count_of_a_lot_in_a_bin_counts_the_lot_and_the_bin_takes_the_difference(binned_lots):
    b = binned_lots
    same = refused(b, "record_stock_count", {"lines": [{"item": JAR, "lot": "A", "counted": "6", "bin": "B1"}]})
    assert same.code == "count_matches"
    assert places(b, JAR) == {"B1": D("10"), "unassigned": D("0")}

    shown, out = approved(b, "record_stock_count", lines=[{"item": JAR, "lot": "A", "counted": "5", "bin": "B1"}])
    assert out.data["adjustments"] == 1
    assert b.posting("stock_count", out.data["voucher_id"]) == [("1131", None, D("0.00"), D("5.00")),
                                                                ("5200", None, D("5.00"), D("0.00"))]
    assert lots(b) == {"A": (D("5"), D("25.00")), "B": (D("4"), D("32.00"))}
    assert places(b, JAR) == {"B1": D("9"), "unassigned": D("0")}

    shown = card(b, "record_stock_count", lines=[{"item": JAR, "lot": "B", "counted": "4", "bin": "B1"},
                                                 {"item": "Widget", "counted": "99"}])
    assert [text for label, text in shown.card["lines"] if label == f"{JAR} @ B1"][0].endswith("; no adjustment")
    _, out = approved(b, "record_stock_count", lines=[{"item": JAR, "lot": "B", "counted": "4", "bin": "B1"},
                                                      {"item": "Widget", "counted": "99"}])
    assert out.data["adjustments"] == 1
    assert lots(b) == {"A": (D("5"), D("25.00")), "B": (D("4"), D("32.00"))}
    assert places(b, JAR) == {"B1": D("9"), "unassigned": D("0")}
    b.verify()


def test_the_count_card_says_the_lot_is_counted_in_the_warehouse_and_the_bin_takes_the_difference(binned_lots):
    b = binned_lots
    shown = card(b, "record_stock_count", lines=[{"item": JAR, "lot": "A", "counted": "5", "bin": "B1"}])
    rows = shown.card["lines"]
    at = rows.index([f"{JAR} @ B1", "Main Warehouse: lot A: books 6, counted 5, difference -1 each, "
                                    "value 5.00 USD; FIFO cost"])
    assert rows[at + 1] == ["Bin B1", "A: 5 in Main Warehouse; B1 takes the difference of -1."]


def test_a_lot_found_fuller_in_a_bin_puts_the_gain_into_the_bin(binned_lots):
    b = binned_lots
    shown, out = approved(b, "record_stock_count", lines=[{"item": JAR, "lot": "B", "counted": "6", "bin": "B1"}])
    assert ["Bin B1", "B: 6 in Main Warehouse; B1 takes the difference of +2."] in shown.card["lines"]
    assert lots(b)["B"][0] == D("6")
    assert places(b, JAR) == {"B1": D("12"), "unassigned": D("0")}
    b.verify()


def test_a_sheet_line_of_a_lot_in_a_bin_counts_the_lot_and_says_so(binned_lots):
    b = binned_lots
    shown, out = approved(b, "record_count_sheet", plan=planned(b),
                          lines=[{"item": JAR, "lot": "A", "quantity": "4", "bin": "B1"}])
    assert figures(shown)[f"{JAR} lot A @ B1"] == ["6", "4", "-2", "10.00"]
    assert ["Bin B1", "A: 4 in Main Warehouse; B1 takes the difference of -2."] in shown.card["lines"]
    assert lots(b) == {"A": (D("4"), D("20.00")), "B": (D("4"), D("32.00"))}
    assert places(b, JAR) == {"B1": D("8"), "unassigned": D("0")}
    b.verify()


def test_a_bin_that_holds_less_than_the_losses_of_its_lots_is_refused_naming_the_bin(engine):
    b = jar_books(engine, "Short Bin Co", ("A", "6", "5.00"), ("B", "4", "8.00"))
    approved(b, "add_bin", warehouse="Main Warehouse", code="B1")
    put(b, JAR, "5", "B1")
    no = refused(b, "record_stock_count", {"lines": [{"item": JAR, "lot": "A", "counted": "3", "bin": "B1"},
                                                     {"item": JAR, "lot": "B", "counted": "1", "bin": "B1"}]})
    assert no.code == "bin_short"
    assert no.data["bin"] == "B1" and no.data["have"] == "5" and no.data["asked"] == "6"
    no = refused(b, "record_count_sheet", {"plan": planned(b),
                                           "lines": [{"item": JAR, "lot": "A", "quantity": "0", "bin": "B1"}]})
    assert no.code == "bin_short"
    assert no.data["bin"] == "B1" and no.data["have"] == "5" and no.data["asked"] == "6"
    assert places(b, JAR) == {"B1": D("5"), "unassigned": D("5")}
    assert lots(b) == {"A": (D("6"), D("30.00")), "B": (D("4"), D("32.00"))}
