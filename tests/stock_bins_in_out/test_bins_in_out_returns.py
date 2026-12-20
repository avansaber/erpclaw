"""Returning goods to the supplier from a bin. A return line that names a bin takes its goods out of it, and more
than the bin holds is refused in the bin move's words. A line with no bin takes the stock outside bins when that
covers it, as a delivery does; else it is refused as `bin_required`, naming the bins and the way: name the bin. Two
or more lines of one item with no bin must fit outside bins together, so the commit cannot refuse what the card
allowed. The check after the return's entry is written is that the bins hold no more than the warehouse: with 190 on
hand and 100 in bin A-01, a return of 90 with no bin leaves 100 in the bin and 100 on hand, and is right.

The worked example: 100 widgets at 12.00 in Main Warehouse, some of them in bin A-01."""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from bins_in_out_books import (approved, books, card, ledger_lines, lines, places, put, received, refused,
                               returning, stock_lines)

from erpclaw_purchases.returns import ReturnLineInput

D = Decimal
WAY = "Name the bin the goods leave from."


def test_a_return_line_with_a_bin_takes_its_goods_out_of_it(engine):
    b = books(engine, ("A-01", "60"))
    number = received(b, "20", bin="A-01")
    assert places(b, "Widget") == {"A-01": D("80"), "B-01": D("0"), "unassigned": D("40")}
    fields = returning(number, {"item": "Widget", "quantity": "5", "bin": "A-01"})
    shown = card(b, "return_to_supplier", **fields)
    assert lines(shown, "Widget @ A-01") == [["Widget @ A-01", "5 out of bin A-01, 75 unit there after"]]
    approved(b, "return_to_supplier", **fields)
    assert b.head("Widget", "Main Warehouse") == (D("115"), D("1380.00"))
    assert places(b, "Widget") == {"A-01": D("75"), "B-01": D("0"), "unassigned": D("40")}
    b.verify()


def test_more_than_the_bin_holds_is_refused_in_the_bin_moves_words(engine):
    b = books(engine, ("A-01", "60"))
    number = received(b, "20")
    before = ledger_lines(b)
    no = refused(b, "return_to_supplier", returning(number, {"item": "Widget", "quantity": "5", "bin": "B-01"}))
    assert (no.code, str(no)) == ("bin_short", "Only 0 unit of Widget are in bin B-01 in Main Warehouse; 5 were "
                                                "asked.")
    assert ledger_lines(b) == before


def test_a_return_line_without_a_bin_takes_the_stock_outside_bins(engine):
    b = books(engine, ("A-01", "60"))
    number = received(b, "20")
    shown, _ = approved(b, "return_to_supplier", **returning(number, {"item": "Widget", "quantity": "5"}))
    assert not [line for line in shown.card["lines"] if "@" in line[0]]
    assert b.head("Widget", "Main Warehouse") == (D("115"), D("1380.00"))
    assert places(b, "Widget") == {"A-01": D("60"), "B-01": D("0"), "unassigned": D("55")}
    b.verify()


def test_a_return_that_leaves_the_bins_as_full_as_the_warehouse_passes(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "90")
    assert b.head("Widget", "Main Warehouse") == (D("190"), D("2280.00"))
    approved(b, "return_to_supplier", **returning(number, {"item": "Widget", "quantity": "90"}))
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("100"), "B-01": D("0"), "unassigned": D("0")}
    b.verify()


def test_a_return_line_without_a_bin_is_refused_when_the_stock_outside_bins_is_too_small(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "10")  # no bin of its own, so a return with no bin takes the stock outside bins
    put(b, "Widget", "10", "A-01")
    before, entries = ledger_lines(b), stock_lines(b, "purchase_return")
    no = refused(b, "return_to_supplier", returning(number, {"item": "Widget", "quantity": "3"}))
    assert (no.code, str(no)) == ("bin_required", "Widget in Main Warehouse is in bin A-01 (110 unit); only 0 unit "
                                                  f"are outside a bin. {WAY}")
    assert (no.data["field"], no.data["bins"]) == ("lines.0.bin", ["A-01"])
    assert (ledger_lines(b), stock_lines(b, "purchase_return")) == (before, entries)
    assert places(b, "Widget") == {"A-01": D("110"), "B-01": D("0"), "unassigned": D("0")}


def test_lines_without_a_bin_must_fit_outside_bins_together(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "20")
    put(b, "Widget", "10", "A-01")
    assert places(b, "Widget") == {"A-01": D("110"), "B-01": D("0"), "unassigned": D("10")}
    no = refused(b, "return_to_supplier", returning(number, {"item": "Widget", "quantity": "6"},
                                                    {"item": "Widget", "quantity": "6"}))
    assert (no.code, str(no)) == ("bin_required", "Widget in Main Warehouse is in bin A-01 (110 unit); only 10 unit "
                                                  f"are outside a bin. {WAY}")
    assert (no.data["field"], no.data["bins"], no.data["outside"]) == ("lines.1.bin", ["A-01"], "10")

    approved(b, "return_to_supplier", **returning(number, {"item": "Widget", "quantity": "5"},
                                                  {"item": "Widget", "quantity": "5"}))
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D("110"), "B-01": D("0"), "unassigned": D("0")}
    b.verify()


def test_a_line_from_a_bin_does_not_count_against_the_stock_outside_bins(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "20")
    put(b, "Widget", "10", "A-01")
    approved(b, "return_to_supplier", **returning(number, {"item": "Widget", "quantity": "8", "bin": "A-01"},
                                                  {"item": "Widget", "quantity": "10"}))
    assert b.head("Widget", "Main Warehouse") == (D("102"), D("1224.00"))
    assert places(b, "Widget") == {"A-01": D("102"), "B-01": D("0"), "unassigned": D("0")}
    b.verify()


def test_an_unknown_bin_names_the_return_line(engine):
    b = books(engine, ("A-01", "60"))
    number = received(b, "20")
    no = refused(b, "return_to_supplier", returning(number, {"item": "Widget", "quantity": "1"},
                                                    {"item": "Widget", "quantity": "1", "bin": "Z-9"}))
    assert (no.code, no.data["field"]) == ("bin_unknown", "lines.1.bin")


def test_a_return_bin_field_holds_at_most_forty_characters():
    assert ReturnLineInput(item="Widget", quantity="1", bin="B" * 40).bin == "B" * 40
    with pytest.raises(ValidationError):
        ReturnLineInput(item="Widget", quantity="1", bin="B" * 41)
