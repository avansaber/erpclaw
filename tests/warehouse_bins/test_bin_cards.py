"""Adding bins and moving goods between them: the cards, the bin read, and nothing posted.

The worked example: 100 widgets at 12.00 in Main Warehouse, two bins added, 60 put into A-01 and 25 moved on to
A-02. Each card shows each place after the move and the unchanged warehouse total; the read shows each bin and the
unassigned rest with its value pro rata; the stock list, the head and the ledger stay as they were.
"""
from __future__ import annotations

from decimal import Decimal

from bin_books import DAY, amounts, approved, card, figures, fresh, ledger_lines, lines, read

NOTHING_MOVES = "Nothing posts to the books: the warehouse total is unchanged."


def test_two_bins_take_the_goods_and_the_warehouse_total_stays(engine):
    b = fresh(engine)
    lines_before = ledger_lines(b)

    shown, out = approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    assert shown.card["filled_in"] == [{"field": "kind", "value": "bin", "why": "default",
                                        "text": "bin: you did not name a kind, so the place is a plain bin."}]
    assert shown.card["books"] == ["Nothing posts to the books."]
    assert shown.card["amounts"] == []
    assert out.data == {"code": "A-01", "warehouse": "Main Warehouse"}
    _, out = approved(b, "add_bin", warehouse="Main Warehouse", code="A-02")
    assert out.data == {"code": "A-02", "warehouse": "Main Warehouse"}

    shown, out = approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="60",
                          to_bin="A-01")
    assert figures(shown) == {"Item": ["60"], "From unassigned": ["40"], "To A-01": ["60"],
                              "Warehouse total": ["100", "1200.00"]}
    assert shown.card["books"] == [NOTHING_MOVES]
    assert shown.card.get("filled_in", []) == []
    assert out.data == {"from_bin": "unassigned", "to_bin": "A-01", "quantity": "60"}

    shown, _ = approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="25",
                        from_bin="A-01", to_bin="A-02")
    assert figures(shown) == {"Item": ["25"], "From A-01": ["35"], "To A-02": ["25"],
                              "Warehouse total": ["100", "1200.00"]}

    got = read(b, "get_bin_stock", item="Widget")
    assert got.data == {"count": 3}
    assert amounts(got) == [
        ("bin_qty", "Main Warehouse | A-01 | Widget", "35"),
        ("bin_value", "Main Warehouse | A-01 | Widget", "420.00"),
        ("bin_qty", "Main Warehouse | A-02 | Widget", "25"),
        ("bin_value", "Main Warehouse | A-02 | Widget", "300.00"),
        ("bin_qty", "Main Warehouse | unassigned | Widget", "40"),
        ("bin_value", "Main Warehouse | unassigned | Widget", "480.00")]

    stock = read(b, "list_stock", item="Widget")
    assert stock.data == {"count": 1, "page": 1}
    assert [(a.what, a.of, a.value) for a in stock.amounts if a.what in ("on_hand", "value")] == [
        ("on_hand", "Widget @ Main Warehouse", "100"), ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "TOTAL", "100"), ("value", "TOTAL", "1200.00")]
    assert b.head("Widget", "Main Warehouse") == (Decimal("100"), Decimal("1200.00"))
    assert ledger_lines(b) == lines_before
    b.verify()


def test_goods_go_back_to_unassigned_and_an_empty_place_leaves_the_read(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01", kind="shelf")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="100", to_bin="A-01")
    got = read(b, "get_bin_stock", item="Widget", warehouse="Main Warehouse")
    assert got.data == {"count": 1}
    assert amounts(got) == [("bin_qty", "Main Warehouse | A-01 | Widget", "100"),
                            ("bin_value", "Main Warehouse | A-01 | Widget", "1200.00")]

    shown, out = approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="30",
                          from_bin="A-01")
    assert figures(shown) == {"Item": ["30"], "From A-01": ["70"], "To unassigned": ["30"],
                              "Warehouse total": ["100", "1200.00"]}
    assert out.data == {"from_bin": "A-01", "to_bin": "unassigned", "quantity": "30"}
    assert amounts(read(b, "get_bin_stock", item="Widget")) == [
        ("bin_qty", "Main Warehouse | A-01 | Widget", "70"),
        ("bin_value", "Main Warehouse | A-01 | Widget", "840.00"),
        ("bin_qty", "Main Warehouse | unassigned | Widget", "30"),
        ("bin_value", "Main Warehouse | unassigned | Widget", "360.00")]


def test_the_value_shares_add_up_to_the_head(engine):
    b = fresh(engine)
    b.receive("Widget", "Main Warehouse", "1", "0.01", DAY)
    for code in ("A-01", "A-02"):
        approved(b, "add_bin", warehouse="Main Warehouse", code=code)
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="33", to_bin="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="34", to_bin="A-02")
    got = read(b, "get_bin_stock", item="Widget")
    values = [Decimal(a.value) for a in got.amounts if a.what == "bin_value"]
    assert sum(values) == b.head("Widget", "Main Warehouse")[1]
    assert [a.value for a in got.amounts if a.what == "bin_qty"] == ["33", "34", "34"]


def test_an_item_in_no_bin_reads_its_unassigned_stock_alone(engine):
    b = fresh(engine)
    got = read(b, "get_bin_stock", item="Widget")
    assert got.data == {"count": 1}
    assert amounts(got) == [("bin_qty", "Main Warehouse | unassigned | Widget", "100"),
                            ("bin_value", "Main Warehouse | unassigned | Widget", "1200.00")]
    assert lines(card(b, "add_bin", warehouse="Main Warehouse", code="Cold-1", kind="cold_room"),
                 "Warehouse", "Bin", "Kind") == [
        ["Warehouse", "Main Warehouse"], ["Bin", "Cold-1"], ["Kind", "cold_room"]]
