"""What each kind of count line counts, on a count sheet and on a stock count, with bins and without: a true count
moves nothing, and a count 2 short loses 2 from the right stock at that stock's cost.

    lot item, a lot named, no bins          the lot in the warehouse
    lot item, a lot named, a bin named      the lot in the warehouse; the bin takes the difference
    lot item, no lot, no bins               the stock outside any lot (a count sheet only)
    lot item, no lot, a bin named           the stock outside any lot in the warehouse; the bin takes the difference
                                            (a count sheet only)
    item without lots, no bins              the warehouse
    item without lots, a bin named          the bin

A stock count refuses a line with no lot for an item whose lots hold stock, and asks for the lot. Two moves of one
item on one count, losses, gains or one of each, each take the next entry number of that item's books.

The books: Main Warehouse holds 100 Widget at 12.00, kept at moving average and without lots. Glass Jar, kept by
FIFO, holds 20 outside any lot from before it was tracked by lot, then lot A-77 100 and lot B-12 50. Most tests give
the three a different cost (4.00, 5.00 and 6.00), so a loss taken from the wrong stock shows in its value.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from rule_books import approved, binned, figures, fresh, places, put, refused, supplier

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_stock import tables as t
from erpclaw_stock.lots import lots_on_hand

D = Decimal
JAR = "Glass Jar"
WIDGET = "Widget"
HOME = "Main Warehouse"
REST, A77, B12 = "4.00", "5.00", "6.00"
JAR_LOTS = {"A-77": (D("100"), D("500.00")), "B-12": (D("50"), D("300.00"))}
JAR_HEAD = (D("170"), D("880.00"))


def jar_books(engine, name: str, rest: str = REST, a77: str = A77, b12: str = B12, *, in_bin: bool = False):
    """The bin tests' books with Glass Jar, kept by FIFO: 20 received outside any lot at `rest`, then lot A-77 100 at
    `a77` and lot B-12 50 at `b12`; with `in_bin`, all 170 put into bin B1 of Main Warehouse."""
    b = fresh(engine, name)
    supplier(b)
    approved(b, "add_item", name=JAR, price="9.00", kind="stock", valuation_method="fifo")
    with b.engine.connect() as conn:
        b.ids[JAR] = masters.find_item(b.ctx(conn), JAR)["id"]
    received(b, {"item": JAR, "quantity": "20", "rate": rest})
    # the item card refuses a lot mark on goods already held; older books hold it, as the stock outside lots shows
    with b.engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.id == b.ids[JAR]).values(lot_tracked=True,
                                                                              lot_required_on="receipt"))
    received(b, {"item": JAR, "quantity": "100", "rate": a77, "lot": "A-77"},
             {"item": JAR, "quantity": "50", "rate": b12, "lot": "B-12"})
    if in_bin:
        binned(b, "B1")
        put(b, JAR, "170", "B1")
        assert places(b, JAR) == {"B1": D("170"), "unassigned": D("0")}
    return b


def widget_books(engine, name: str, *, in_bin: bool = False):
    """The bin tests' books: 100 Widget at 12.00 in Main Warehouse; with `in_bin`, 60 of them put into bin B1."""
    b = fresh(engine, name)
    if in_bin:
        binned(b, "B1")
        put(b, WIDGET, "60", "B1")
        assert places(b, WIDGET) == {"B1": D("60"), "unassigned": D("40")}
    return b


def received(b, *lines: dict) -> None:
    """Goods received into Main Warehouse from the supplier, still owed, by approved card."""
    approved(b, "record_goods_received", supplier="Elm Bearing Foundry", settlement="still_owed", warehouse=HOME,
             lines=list(lines))


def lots(b) -> dict[str, tuple[Decimal, Decimal]]:
    """What each lot of Glass Jar holds in Main Warehouse, (quantity, value) by lot number."""
    with b.engine.connect() as conn:
        hands = lots_on_hand(b.ctx(conn), b.ids[JAR], b.ids[HOME])
    return {h.number: (h.qty, h.value) for h in hands if h.qty > 0}


def moves(b, voucher_id: str) -> list[tuple[str, Decimal, Decimal, str | None]]:
    """The count's stock moves in entry order: (direction, quantity, value, lot number or None)."""
    e, lot = t.entry, t.metadata.tables["stock_lot"]
    with b.engine.connect() as conn:
        rows = conn.execute(select(e.c.direction, e.c.qty, e.c.value, lot.c.number).outerjoin(
            lot, lot.c.id == e.c.lot_id).where(e.c.company_id == b.company, e.c.voucher_id == voucher_id).order_by(
            e.c.item_id, e.c.seq)).all()
    return [(direction, D(qty), D(value), number) for direction, qty, value, number in rows]


def loss(value: str) -> list[tuple]:
    """The posting of a count loss on the bin tests' books: inventory (1131) credited, stock adjustment debited."""
    return [("1131", None, D("0.00"), D(value)), ("5200", None, D(value), D("0.00"))]


def planned(b) -> str:
    """A count of Main Warehouse planned by card; its number."""
    return approved(b, "plan_stock_count", warehouse=HOME)[1].data["number"]


def count_sheet(b, *lines: dict):
    """A count sheet against a new plan of Main Warehouse, approved; (card, outcome)."""
    return approved(b, "record_count_sheet", plan=planned(b), lines=list(lines))


def stock_count(b, *lines: dict):
    """A stock count, approved; (card, outcome)."""
    return approved(b, "record_stock_count", lines=list(lines))


def nothing_moved(b, out) -> None:
    """A count sheet that matched: no adjustment, no stock move and no posting."""
    assert out.data["adjustments"] == 0
    assert moves(b, out.data["voucher_id"]) == []
    assert b.posting("stock_count", out.data["voucher_id"]) == []


def matches(b, *lines: dict) -> None:
    """A stock count that matches the books is refused as nothing to adjust."""
    assert refused(b, "record_stock_count", {"lines": list(lines)}).code == "count_matches"


# ---------------------------------------------------------------- a lot named, no bins


@pytest.fixture
def jar(engine):
    b = jar_books(engine, "Count Rule Co")
    assert lots(b) == JAR_LOTS and b.head(JAR, HOME) == JAR_HEAD
    return b


def test_a_lot_line_without_bins_on_a_count_sheet(jar):
    b = jar
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "100"})
    assert figures(shown)[f"{JAR} lot A-77"] == ["100", "100", "0"]
    nothing_moved(b, out)
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98"})
    assert figures(shown)[f"{JAR} lot A-77"] == ["100", "98", "-2", "10.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77")]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("10.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("50"), D("300.00"))}
    assert b.head(JAR, HOME) == (D("168"), D("870.00"))
    b.verify()


def test_a_lot_line_without_bins_on_a_stock_count(jar):
    b = jar
    matches(b, {"item": JAR, "lot": "A-77", "counted": "100"})
    _, out = stock_count(b, {"item": JAR, "lot": "A-77", "counted": "98"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77")]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("10.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("50"), D("300.00"))}
    assert b.head(JAR, HOME) == (D("168"), D("870.00"))
    b.verify()


# ---------------------------------------------------------------- a lot named, in a bin


@pytest.fixture
def jar_in_bin(engine):
    b = jar_books(engine, "Count Rule Bin Co", in_bin=True)
    assert lots(b) == JAR_LOTS and b.head(JAR, HOME) == JAR_HEAD
    return b


def test_a_lot_line_with_a_bin_on_a_count_sheet(jar_in_bin):
    b = jar_in_bin
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "100", "bin": "B1"})
    assert figures(shown)[f"{JAR} lot A-77 @ B1"] == ["100", "100", "0"]
    nothing_moved(b, out)
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98", "bin": "B1"})
    assert figures(shown)[f"{JAR} lot A-77 @ B1"] == ["100", "98", "-2", "10.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77")]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("10.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("50"), D("300.00"))}
    assert places(b, JAR) == {"B1": D("168"), "unassigned": D("0")}
    assert b.head(JAR, HOME) == (D("168"), D("870.00"))
    b.verify()


def test_a_lot_line_with_a_bin_on_a_stock_count(jar_in_bin):
    b = jar_in_bin
    matches(b, {"item": JAR, "lot": "A-77", "counted": "100", "bin": "B1"})
    _, out = stock_count(b, {"item": JAR, "lot": "A-77", "counted": "98", "bin": "B1"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77")]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("10.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("50"), D("300.00"))}
    assert places(b, JAR) == {"B1": D("168"), "unassigned": D("0")}
    b.verify()


# ---------------------------------------------------------------- no lot named, for an item whose lots hold stock


def test_a_line_with_no_lot_without_bins_on_a_count_sheet_counts_the_stock_outside_lots(jar):
    b = jar
    shown, out = count_sheet(b, {"item": JAR, "quantity": "20"})
    assert figures(shown)[JAR] == ["20", "20", "0"]
    nothing_moved(b, out)
    shown, out = count_sheet(b, {"item": JAR, "quantity": "18"})
    assert figures(shown)[JAR] == ["20", "18", "-2", "8.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("8.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("8.00")
    assert lots(b) == JAR_LOTS
    assert b.head(JAR, HOME) == (D("168"), D("872.00"))
    b.verify()


def test_a_line_with_a_bin_and_no_lot_on_a_count_sheet_counts_the_stock_outside_lots(jar_in_bin):
    b = jar_in_bin
    shown, out = count_sheet(b, {"item": JAR, "quantity": "20", "bin": "B1"})
    assert figures(shown)[f"{JAR} @ B1"] == ["20", "20", "0"]
    nothing_moved(b, out)
    assert places(b, JAR) == {"B1": D("170"), "unassigned": D("0")}
    shown, out = count_sheet(b, {"item": JAR, "quantity": "18", "bin": "B1"})
    assert figures(shown)[f"{JAR} @ B1"] == ["20", "18", "-2", "8.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("8.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("8.00")
    assert lots(b) == JAR_LOTS
    assert places(b, JAR) == {"B1": D("168"), "unassigned": D("0")}
    assert b.head(JAR, HOME) == (D("168"), D("872.00"))
    b.verify()


def test_a_line_with_a_bin_and_no_lot_found_fuller_puts_the_gain_outside_lots_into_the_bin(jar_in_bin):
    b = jar_in_bin
    shown, out = count_sheet(b, {"item": JAR, "quantity": "22", "bin": "B1"})
    assert figures(shown)[f"{JAR} @ B1"][:3] == ["20", "22", "2"]
    assert [(direction, qty, lot) for direction, qty, _, lot in moves(b, out.data["voucher_id"])] == \
        [("in", D("2"), None)]
    assert lots(b) == JAR_LOTS
    assert places(b, JAR) == {"B1": D("172"), "unassigned": D("0")}
    b.verify()


def test_a_true_count_of_the_stock_outside_lots_in_a_bin_takes_nothing_from_the_lot_beside_it(engine):
    b = fresh(engine, "Count Rule One Lot Co")
    supplier(b)
    approved(b, "add_item", name=JAR, price="9.00", kind="stock", valuation_method="fifo")
    with b.engine.connect() as conn:
        b.ids[JAR] = masters.find_item(b.ctx(conn), JAR)["id"]
    received(b, {"item": JAR, "quantity": "20", "rate": "5.00"})
    with b.engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.id == b.ids[JAR]).values(lot_tracked=True,
                                                                              lot_required_on="receipt"))
    received(b, {"item": JAR, "quantity": "100", "rate": "5.00", "lot": "A-77"})
    binned(b, "B1")
    put(b, JAR, "120", "B1")
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "100", "bin": "B1"},
                             {"item": JAR, "quantity": "20", "bin": "B1"})
    assert figures(shown)[f"{JAR} @ B1"] == ["20", "20", "0"]
    nothing_moved(b, out)
    assert lots(b) == {"A-77": (D("100"), D("500.00"))}
    assert places(b, JAR) == {"B1": D("120"), "unassigned": D("0")}
    b.verify()


@pytest.mark.parametrize("in_bin", [False, True], ids=["no-bins", "a-bin"])
def test_a_stock_count_line_with_no_lot_for_an_item_whose_lots_hold_stock_asks_for_the_lot(engine, in_bin):
    b = jar_books(engine, "Count Rule Ask Co", in_bin=in_bin)
    line = {"item": JAR, "counted": "18", **({"bin": "B1"} if in_bin else {})}
    no = refused(b, "record_stock_count", {"lines": [line]})
    assert no.code == "lot_required"
    assert lots(b) == JAR_LOTS and b.head(JAR, HOME) == JAR_HEAD


# ---------------------------------------------------------------- an item without lots


@pytest.fixture
def widget(engine):
    return widget_books(engine, "Count Rule Widget Co")


@pytest.fixture
def widget_in_bin(engine):
    return widget_books(engine, "Count Rule Widget Bin Co", in_bin=True)


def test_an_item_without_lots_and_without_bins_on_a_count_sheet(widget):
    b = widget
    _, out = count_sheet(b, {"item": WIDGET, "quantity": "100"})
    nothing_moved(b, out)
    shown, out = count_sheet(b, {"item": WIDGET, "quantity": "98"})
    assert figures(shown)[WIDGET] == ["100", "98", "-2", "24.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("24.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("24.00")
    assert b.head(WIDGET, HOME) == (D("98"), D("1176.00"))
    b.verify()


def test_an_item_without_lots_and_without_bins_on_a_stock_count(widget):
    b = widget
    matches(b, {"item": WIDGET, "counted": "100"})
    _, out = stock_count(b, {"item": WIDGET, "counted": "98"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("24.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("24.00")
    assert b.head(WIDGET, HOME) == (D("98"), D("1176.00"))
    b.verify()


def test_an_item_without_lots_in_a_bin_on_a_count_sheet_counts_the_bin(widget_in_bin):
    b = widget_in_bin
    shown, out = count_sheet(b, {"item": WIDGET, "quantity": "60", "bin": "B1"})
    assert figures(shown)[f"{WIDGET} @ B1"] == ["60", "60", "0"]
    nothing_moved(b, out)
    shown, out = count_sheet(b, {"item": WIDGET, "quantity": "58", "bin": "B1"})
    assert figures(shown)[f"{WIDGET} @ B1"] == ["60", "58", "-2", "24.00"]
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("24.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("24.00")
    assert places(b, WIDGET) == {"B1": D("58"), "unassigned": D("40")}
    assert b.head(WIDGET, HOME) == (D("98"), D("1176.00"))
    b.verify()


def test_an_item_without_lots_in_a_bin_on_a_stock_count_counts_the_bin(widget_in_bin):
    b = widget_in_bin
    matches(b, {"item": WIDGET, "counted": "60", "bin": "B1"})
    _, out = stock_count(b, {"item": WIDGET, "counted": "58", "bin": "B1"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("24.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("24.00")
    assert places(b, WIDGET) == {"B1": D("58"), "unassigned": D("40")}
    assert b.head(WIDGET, HOME) == (D("98"), D("1176.00"))
    b.verify()


# ---------------------------------------------------------------- two lines of one item, two lots, both short


TWO_LOTS_SHORT = [("out", D("2"), D("10.00"), "A-77"), ("out", D("2"), D("12.00"), "B-12")]


def test_two_lots_of_one_item_both_short_on_a_count_sheet(jar):
    b = jar
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "100"},
                         {"item": JAR, "lot": "B-12", "quantity": "50"})
    nothing_moved(b, out)
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98"},
                         {"item": JAR, "lot": "B-12", "quantity": "48"})
    assert out.data["adjustments"] == 2
    assert moves(b, out.data["voucher_id"]) == TWO_LOTS_SHORT
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("22.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("48"), D("288.00"))}
    assert b.head(JAR, HOME) == (D("166"), D("858.00"))
    b.verify()


def test_two_lots_of_one_item_both_short_on_a_stock_count(jar):
    b = jar
    matches(b, {"item": JAR, "lot": "A-77", "counted": "100"}, {"item": JAR, "lot": "B-12", "counted": "50"})
    _, out = stock_count(b, {"item": JAR, "lot": "A-77", "counted": "98"},
                         {"item": JAR, "lot": "B-12", "counted": "48"})
    assert out.data["adjustments"] == 2
    assert moves(b, out.data["voucher_id"]) == TWO_LOTS_SHORT
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("22.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("48"), D("288.00"))}
    assert b.head(JAR, HOME) == (D("166"), D("858.00"))
    b.verify()


# ---------------------------------------------------------------- the count plan of a lot item in a bin


@pytest.fixture
def planned_jar_in_bin(engine):
    """Lots A-77 100 and B-12 50 and 20 outside lots of Glass Jar, all at 5.00, all in bin B1."""
    b = jar_books(engine, "Count Plan Bin Co", "5.00", "5.00", "5.00", in_bin=True)
    assert lots(b) == {"A-77": (D("100"), D("500.00")), "B-12": (D("50"), D("250.00"))}
    assert b.head(JAR, HOME) == (D("170"), D("850.00"))
    return b


def test_the_count_plan_of_a_lot_item_in_a_bin_counted_true_moves_nothing_and_posts_nothing(planned_jar_in_bin):
    b = planned_jar_in_bin
    shown, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "100", "bin": "B1"},
                             {"item": JAR, "lot": "B-12", "quantity": "50", "bin": "B1"},
                             {"item": JAR, "quantity": "20", "bin": "B1"})
    shown_figures = figures(shown)
    assert shown_figures[f"{JAR} lot A-77 @ B1"] == ["100", "100", "0"]
    assert shown_figures[f"{JAR} lot B-12 @ B1"] == ["50", "50", "0"]
    assert shown_figures[f"{JAR} @ B1"] == ["20", "20", "0"]
    nothing_moved(b, out)
    assert lots(b) == {"A-77": (D("100"), D("500.00")), "B-12": (D("50"), D("250.00"))}
    assert places(b, JAR) == {"B1": D("170"), "unassigned": D("0")}
    assert b.head(JAR, HOME) == (D("170"), D("850.00"))
    b.verify()


def test_the_count_plan_of_a_lot_item_in_a_bin_each_line_2_short_loses_2_from_each(planned_jar_in_bin):
    b = planned_jar_in_bin
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98", "bin": "B1"},
                         {"item": JAR, "lot": "B-12", "quantity": "48", "bin": "B1"},
                         {"item": JAR, "quantity": "18", "bin": "B1"})
    assert out.data["adjustments"] == 3
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77"),
                                                ("out", D("2"), D("10.00"), "B-12"),
                                                ("out", D("2"), D("10.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("30.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("48"), D("240.00"))}
    assert places(b, JAR) == {"B1": D("164"), "unassigned": D("0")}
    assert b.head(JAR, HOME) == (D("164"), D("820.00"))
    b.verify()


# ---------------------------------------------------------------- two moves of one item: gains, and one of each


@pytest.fixture
def even_jar(engine):
    """Glass Jar with 20 outside lots, lot A-77 100 and lot B-12 50, all at 5.00, and no bins."""
    b = jar_books(engine, "Count Moves Co", "5.00", "5.00", "5.00")
    assert b.head(JAR, HOME) == (D("170"), D("850.00"))
    return b


def test_two_lots_of_one_item_both_found_fuller_on_a_count_sheet(even_jar):
    b = even_jar
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "102"},
                         {"item": JAR, "lot": "B-12", "quantity": "52"})
    assert moves(b, out.data["voucher_id"]) == [("in", D("2"), D("10.00"), "A-77"),
                                                ("in", D("2"), D("10.00"), "B-12")]
    assert lots(b) == {"A-77": (D("102"), D("510.00")), "B-12": (D("52"), D("260.00"))}
    assert b.head(JAR, HOME) == (D("174"), D("870.00"))
    b.verify()


def test_one_lot_short_and_one_found_fuller_on_a_count_sheet(even_jar):
    b = even_jar
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98"},
                         {"item": JAR, "lot": "B-12", "quantity": "53"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77"),
                                                ("in", D("3"), D("15.00"), "B-12")]
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("53"), D("265.00"))}
    assert b.head(JAR, HOME) == (D("171"), D("855.00"))
    b.verify()


def test_a_lot_and_the_stock_outside_lots_both_short_on_a_count_sheet(even_jar):
    b = even_jar
    _, out = count_sheet(b, {"item": JAR, "lot": "A-77", "quantity": "98"}, {"item": JAR, "quantity": "18"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77"),
                                                ("out", D("2"), D("10.00"), None)]
    assert b.posting("stock_count", out.data["voucher_id"]) == loss("20.00")
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("50"), D("250.00"))}
    assert b.head(JAR, HOME) == (D("166"), D("830.00"))
    b.verify()


def test_two_lots_of_one_item_both_found_fuller_on_a_stock_count(even_jar):
    b = even_jar
    _, out = stock_count(b, {"item": JAR, "lot": "A-77", "counted": "102"},
                         {"item": JAR, "lot": "B-12", "counted": "52"})
    assert moves(b, out.data["voucher_id"]) == [("in", D("2"), D("10.00"), "A-77"),
                                                ("in", D("2"), D("10.00"), "B-12")]
    assert lots(b) == {"A-77": (D("102"), D("510.00")), "B-12": (D("52"), D("260.00"))}
    assert b.head(JAR, HOME) == (D("174"), D("870.00"))
    b.verify()


def test_one_lot_short_and_one_found_fuller_on_a_stock_count(even_jar):
    b = even_jar
    _, out = stock_count(b, {"item": JAR, "lot": "A-77", "counted": "98"},
                         {"item": JAR, "lot": "B-12", "counted": "53"})
    assert moves(b, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), "A-77"),
                                                ("in", D("3"), D("15.00"), "B-12")]
    assert lots(b) == {"A-77": (D("98"), D("490.00")), "B-12": (D("53"), D("265.00"))}
    assert b.head(JAR, HOME) == (D("171"), D("855.00"))
    b.verify()
