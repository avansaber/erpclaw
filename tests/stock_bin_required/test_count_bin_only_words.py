"""A count sheet line that counts one bin, while its plan line holds the whole warehouse: the card says how much of the
plan's figure lies outside that bin. Every other line adds no words, and the words change no figure, move or posting.

    an item without lots, a bin named, stock outside that bin     the words, for that line
    a lot item whose lots hold none here, a bin named, the same   the words: its plan line is the whole warehouse too
    an item without lots, no bins, or a bin holding all of it     no words
    a lot's line, or the line of the stock outside lots           no words: those lines count the warehouse
    a line the plan does not hold                                 no words

The books: Main Warehouse holds 100 Widget at 12.00, kept at moving average and without lots.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from rule_books import DAY, approved, binned, card, figures, fresh, places, put, supplier

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_stock.bin_rule import LineBin
from erpclaw_stock.count_sheets import SheetObservation, _bin_only_words

D = Decimal
HOME = "Main Warehouse"
WIDGET = "Widget"
GADGET = "Gadget"
JAR = "Glass Jar"
WIDGET_IN_B1 = ("This line counts bin B1 only (60 on the books). The plan's 100 is the whole warehouse: 40 are in "
                "other bins or in no bin, and this sheet does not count them.")


def planned(b) -> str:
    """A count of Main Warehouse planned by card; its number."""
    return approved(b, "plan_stock_count", warehouse=HOME)[1].data["number"]


def counted(b, plan: str, *lines: dict):
    """The count sheet's card against the plan."""
    return card(b, "record_count_sheet", plan=plan, lines=list(lines))


def warnings(shown) -> list[str]:
    return shown.card["warnings"]


def glass_jar(b, outside: str, lot: str | None = None) -> None:
    """Glass Jar, kept by FIFO: `outside` received at 5.00 before it was tracked by lot, then with `lot`, 100 of lot
    A-77 at 5.00."""
    supplier(b)
    approved(b, "add_item", name=JAR, price="9.00", kind="stock", valuation_method="fifo")
    with b.engine.connect() as conn:
        b.ids[JAR] = masters.find_item(b.ctx(conn), JAR)["id"]
    received(b, {"item": JAR, "quantity": outside, "rate": "5.00"})
    # the item card refuses a lot mark on goods already held; older books hold it, as the stock outside lots shows
    with b.engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.id == b.ids[JAR]).values(lot_tracked=True,
                                                                              lot_required_on="receipt"))
    if lot is not None:
        received(b, {"item": JAR, "quantity": lot, "rate": "5.00", "lot": "A-77"})


def received(b, *lines: dict) -> None:
    approved(b, "record_goods_received", supplier="Elm Bearing Foundry", settlement="still_owed", warehouse=HOME,
             lines=list(lines))


@pytest.fixture
def widget_in_b1(engine):
    """100 Widget in Main Warehouse, 60 of them put into bin B1."""
    b = fresh(engine, "Bin Words Co")
    binned(b, "B1")
    put(b, WIDGET, "60", "B1")
    assert places(b, WIDGET) == {"B1": D("60"), "unassigned": D("40")}
    return b


# ---------------------------------------------------------------- the words


def test_a_line_counting_one_bin_of_the_planned_warehouse_says_what_it_leaves_out(widget_in_b1):
    b = widget_in_b1
    plan = planned(b)
    shown = counted(b, plan, {"item": WIDGET, "quantity": "60", "bin": "B1"})
    assert warnings(shown) == [WIDGET_IN_B1]
    assert figures(shown)[f"{WIDGET} @ B1"] == ["60", "60", "0"]
    _, out = approved(b, "record_count_sheet", plan=plan, lines=[{"item": WIDGET, "quantity": "60", "bin": "B1"}])
    assert out.data["adjustments"] == 0
    assert b.posting("stock_count", out.data["voucher_id"]) == []
    assert places(b, WIDGET) == {"B1": D("60"), "unassigned": D("40")}
    assert b.head(WIDGET, HOME) == (D("100"), D("1200.00"))
    b.verify()


def test_the_plans_figure_counted_into_one_bin_is_still_the_same_gain_with_the_words_beside_it(widget_in_b1):
    b = widget_in_b1
    plan = planned(b)
    shown = counted(b, plan, {"item": WIDGET, "quantity": "100", "bin": "B1"})
    assert warnings(shown) == [WIDGET_IN_B1]
    assert figures(shown)[f"{WIDGET} @ B1"] == ["60", "100", "40", "480.00"]
    _, out = approved(b, "record_count_sheet", plan=plan, lines=[{"item": WIDGET, "quantity": "100", "bin": "B1"}])
    assert b.posting("stock_count", out.data["voucher_id"]) == [("1131", None, D("480.00"), D("0.00")),
                                                                ("5200", None, D("0.00"), D("480.00"))]
    assert places(b, WIDGET) == {"B1": D("100"), "unassigned": D("40")}
    assert b.head(WIDGET, HOME) == (D("140"), D("1680.00"))
    b.verify()


def test_other_bins_and_no_bin_both_count_as_outside_the_line(engine):
    b = fresh(engine, "Bin Words Two Co")
    binned(b, "B1", "B2")
    put(b, WIDGET, "60", "B1")
    put(b, WIDGET, "30", "B2")
    shown = counted(b, planned(b), {"item": WIDGET, "quantity": "30", "bin": "B2"})
    assert warnings(shown) == [
        "This line counts bin B2 only (30 on the books). The plan's 100 is the whole warehouse: 70 are in other bins "
        "or in no bin, and this sheet does not count them."]


def test_a_bin_that_holds_none_of_the_item_says_the_whole_warehouse_is_outside_it(engine):
    b = fresh(engine, "Bin Words Empty Co")
    binned(b, "B1")
    shown = counted(b, planned(b), {"item": WIDGET, "quantity": "0", "bin": "B1"})
    assert warnings(shown) == [
        "This line counts bin B1 only (0 on the books). The plan's 100 is the whole warehouse: 100 are in other bins "
        "or in no bin, and this sheet does not count them."]


def test_each_line_counting_one_bin_gets_its_own_words_in_line_order(widget_in_b1):
    b = widget_in_b1
    b.item(GADGET, "15.00")
    b.receive(GADGET, HOME, "50", "8.00", DAY)
    put(b, GADGET, "49", "B1")
    shown = counted(b, planned(b), {"item": GADGET, "quantity": "49", "bin": "B1"},
                    {"item": WIDGET, "quantity": "60", "bin": "B1"})
    assert warnings(shown) == [
        "This line counts bin B1 only (49 on the books). The plan's 50 is the whole warehouse: 1 is in other bins "
        "or in no bin, and this sheet does not count them.",
        WIDGET_IN_B1]


def test_books_moved_since_the_plan_give_what_lies_outside_the_bin_now(widget_in_b1):
    b = widget_in_b1
    plan = planned(b)
    b.receive(WIDGET, HOME, "10", "12.00", DAY)
    shown = counted(b, plan, {"item": WIDGET, "quantity": "60", "bin": "B1"})
    assert warnings(shown) == [
        "Widget moved since the plan: planned 100, books now 110.",
        "This line counts bin B1 only (60 on the books). The plan's 100 is the whole warehouse: 50 are in other bins "
        "or in no bin, and this sheet does not count them."]


def test_a_lot_item_whose_lots_hold_none_here_counts_the_bin_against_the_whole_warehouse(engine):
    b = fresh(engine, "Bin Words Jar Co")
    glass_jar(b, "20")
    binned(b, "B1")
    put(b, JAR, "12", "B1")
    shown = counted(b, planned(b), {"item": JAR, "quantity": "12", "bin": "B1"},
                    {"item": WIDGET, "quantity": "100"})
    assert figures(shown)[f"{JAR} @ B1"] == ["12", "12", "0"]
    assert warnings(shown) == [
        "This line counts bin B1 only (12 on the books). The plan's 20 is the whole warehouse: 8 are in other bins "
        "or in no bin, and this sheet does not count them."]


# ---------------------------------------------------------------- no new words


def test_a_line_without_bins_adds_no_words(engine):
    b = fresh(engine, "Bin Words None Co")
    shown = counted(b, planned(b), {"item": WIDGET, "quantity": "98"})
    assert warnings(shown) == []


def test_a_bin_that_holds_all_the_warehouse_has_adds_no_words(engine):
    b = fresh(engine, "Bin Words All Co")
    binned(b, "B1")
    put(b, WIDGET, "100", "B1")
    shown = counted(b, planned(b), {"item": WIDGET, "quantity": "100", "bin": "B1"})
    assert warnings(shown) == []


def test_a_lot_line_and_the_line_outside_lots_in_a_bin_add_no_words(engine):
    b = fresh(engine, "Bin Words Lots Co")
    glass_jar(b, "20", "100")
    binned(b, "B1")
    put(b, JAR, "100", "B1")
    assert places(b, JAR) == {"B1": D("100"), "unassigned": D("20")}
    shown = counted(b, planned(b), {"item": JAR, "lot": "A-77", "quantity": "100", "bin": "B1"},
                    {"item": JAR, "quantity": "20", "bin": "B1"}, {"item": WIDGET, "quantity": "100"})
    assert figures(shown)[f"{JAR} lot A-77 @ B1"] == ["100", "100", "0"]
    assert figures(shown)[f"{JAR} @ B1"] == ["20", "20", "0"]
    assert warnings(shown) == []


def test_a_line_the_plan_does_not_hold_adds_no_words(widget_in_b1):
    b = widget_in_b1
    plan = planned(b)
    b.item(GADGET, "15.00")
    b.receive(GADGET, HOME, "50", "8.00", DAY)
    put(b, GADGET, "30", "B1")
    shown = counted(b, plan, {"item": GADGET, "quantity": "30", "bin": "B1"})
    assert warnings(shown) == ["1 line not counted"]


def observation(**changes) -> SheetObservation:
    """A Glass Jar line in bin B1 holding 12 of the warehouse's 20, against a plan line of 20."""
    row = dict(number=1, item={"id": "jar", "name": JAR}, lot_id=None, lot_number=None, unit_name=None, pair=None,
               books_qty=D(12), counted=D(12), counted_unit_qty=None, difference=D(0), move=None, rate_used=None,
               supplied_rate=None, planned_qty=D(20), planned_seq=3, bin=LineBin("bin-one", "B1", D(12)),
               warehouse_qty=D(20), outside_lots=False)
    return SheetObservation(**(row | changes))


PLAN_LINE = {"id": "line-one", "item_id": "jar", "lot_id": None}
LOT_LINE = {"id": "line-two", "item_id": "jar", "lot_id": "lot-one"}


def test_the_words_take_the_line_and_its_plan_line_only():
    assert _bin_only_words(observation(), [PLAN_LINE]) == (
        "This line counts bin B1 only (12 on the books). The plan's 20 is the whole warehouse: 8 are in other bins "
        "or in no bin, and this sheet does not count them.")
    assert _bin_only_words(observation(), [PLAN_LINE, {"id": "other", "item_id": "widget", "lot_id": "lot-one"}])


@pytest.mark.parametrize("changes, plan_lines", [
    ({"bin": None}, [PLAN_LINE]),
    ({"lot_id": "lot-one", "lot_number": "A-77"}, [PLAN_LINE]),
    ({"outside_lots": True}, [PLAN_LINE]),
    ({"planned_qty": None, "planned_seq": None}, []),
    ({}, [LOT_LINE, PLAN_LINE]),
    ({"books_qty": D(20), "counted": D(20), "bin": LineBin("bin-one", "B1", D(20))}, [PLAN_LINE]),
    ({"books_qty": D(25), "counted": D(25), "bin": LineBin("bin-one", "B1", D(25))}, [PLAN_LINE]),
], ids=["no-bin", "a-lot", "outside-lots", "not-planned", "plan-line-outside-lots", "bin-holds-all",
        "bin-holds-more"])
def test_every_other_line_adds_no_words(changes, plan_lines):
    assert _bin_only_words(observation(**changes), plan_lines) is None
