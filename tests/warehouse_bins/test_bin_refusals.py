"""What the bin cards refuse, each before a card is made: a code the warehouse already has, a bin that holds stock
made inactive, a move above what its place holds, a place that is not there, and a move to where it starts."""
from __future__ import annotations

from bin_books import amounts, approved, card, fresh, lines, read, refused


def _two_bins(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-02")
    return b


def test_a_code_the_warehouse_has_is_refused_for_a_new_bin_and_a_rename(engine):
    b = _two_bins(engine)
    caught = refused(b, "add_bin", {"warehouse": "Main Warehouse", "code": "A-01"})
    assert (caught.code, caught.message) == ("bin_exists", "Main Warehouse already has a bin A-01.")
    assert refused(b, "add_bin", {"warehouse": "Main Warehouse", "code": "a-01"}).code == "bin_exists"
    caught = refused(b, "rename_bin", {"warehouse": "Main Warehouse", "bin": "A-02", "code": "A-01"})
    assert (caught.code, caught.data["bin"]) == ("bin_exists", "A-01")


def test_a_rename_gives_the_bin_its_new_code_and_keeps_its_stock(engine):
    b = _two_bins(engine)
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", to_bin="A-02")
    shown, out = approved(b, "rename_bin", warehouse="Main Warehouse", bin="a-02", code="B-02")
    assert lines(shown, "Warehouse", "Bin") == [["Warehouse", "Main Warehouse"], ["Bin", "A-02 → B-02"]]
    assert shown.card["books"] == ["Nothing posts to the books."]
    assert out.data == {"code": "B-02", "warehouse": "Main Warehouse", "active": True}
    assert ("bin_qty", "Main Warehouse | B-02 | Widget", "10") in amounts(read(b, "get_bin_stock", item="Widget"))
    caught = refused(b, "rename_bin", {"warehouse": "Main Warehouse", "bin": "A-02", "code": "C-02"})
    assert (caught.code, caught.options) == ("bin_unknown", ["A-01", "B-02"])
    assert refused(b, "rename_bin", {"warehouse": "Main Warehouse", "bin": "B-02", "code": "B-02"}).code == \
        "change_missing"


def test_a_bin_that_holds_stock_cannot_be_made_inactive(engine):
    b = _two_bins(engine)
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", to_bin="A-01")
    caught = refused(b, "rename_bin", {"warehouse": "Main Warehouse", "bin": "A-01", "active": False})
    assert caught.code == "bin_holds_stock"
    assert caught.message == "Bin A-01 still holds 10 Widget; move it out before making the bin inactive."

    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", from_bin="A-01")
    shown, out = approved(b, "rename_bin", warehouse="Main Warehouse", bin="A-01", active=False)
    assert lines(shown, "Bin", "Active") == [["Bin", "A-01"], ["Active", "yes → no"]]
    assert out.data == {"code": "A-01", "warehouse": "Main Warehouse", "active": False}
    caught = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "5",
                                              "to_bin": "A-01"})
    assert caught.code == "bin_inactive"
    _, out = approved(b, "rename_bin", warehouse="Main Warehouse", bin="A-01", active=True)
    assert out.data["active"] is True
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="5", to_bin="A-01")


def test_a_move_above_its_place_is_short(engine):
    b = _two_bins(engine)
    caught = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "101",
                                              "to_bin": "A-01"})
    assert caught.code == "bin_short"
    assert caught.message == "Only 100 unit of Widget are unassigned in Main Warehouse; 101 were asked."
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="60", to_bin="A-01")
    caught = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "61",
                                              "from_bin": "A-01", "to_bin": "A-02"})
    assert (caught.code, caught.data["have"], caught.data["bin"]) == ("bin_short", "60", "A-01")
    caught = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "41",
                                              "from_bin": "A-02"})
    assert (caught.code, caught.data["have"]) == ("bin_short", "0")


def test_a_move_names_two_places_of_the_one_warehouse(engine):
    b = _two_bins(engine)
    b.warehouse("Leeds", b.stock_account("1133", "Finished Goods"))
    approved(b, "add_bin", warehouse="Leeds", code="L-01")
    same = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "1",
                                            "from_bin": "A-01", "to_bin": "a-01"})
    assert same.code == "bin_move_places"
    assert refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget",
                                            "quantity": "1"}).code == "bin_move_places"
    other = refused(b, "move_between_bins", {"warehouse": "Main Warehouse", "item": "Widget", "quantity": "1",
                                             "to_bin": "L-01"})
    assert (other.code, other.options) == ("bin_unknown", ["A-01", "A-02"])
    assert refused(b, "add_bin", {"warehouse": "Main Warehouse", "code": "K-1", "kind": "drawer"}).code == "bin_kind"
    assert refused(b, "add_bin", {"warehouse": "Nowhere", "code": "K-1"}).code.startswith("warehouse")


def test_the_same_code_may_stand_in_two_warehouses(engine):
    b = _two_bins(engine)
    b.warehouse("Leeds", b.stock_account("1133", "Finished Goods"))
    shown = card(b, "add_bin", warehouse="Leeds", code="A-01")
    assert lines(shown, "Warehouse", "Bin") == [["Warehouse", "Leeds"], ["Bin", "A-01"]]
