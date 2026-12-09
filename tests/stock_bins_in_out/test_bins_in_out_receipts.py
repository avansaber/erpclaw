"""Receiving a purchase order into a bin. A receipt line that names a bin of its warehouse puts its accepted goods
away into it, and the card says how many go in and what the bin holds after; a line with none leaves them outside
bins, as before. A line whose goods are all rejected puts nothing away and never reads its bin. A refusal on a line
names the receipt's own line, not the place of the line among those stock got.

The worked example: 100 widgets at 12.00 in Main Warehouse, 60 of them in bin A-01."""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from bins_in_out_books import approved, books, card, ledger_lines, lines, ordered, places, refused

from erpclaw_purchases.receipts import ReceiptLineInput

D = Decimal


@pytest.fixture
def b(engine):
    return books(engine, ("A-01", "60"))


def test_a_receipt_line_with_a_bin_puts_its_goods_away_into_it(b):
    number = ordered(b, "10")
    fields = {"order": number, "lines": [{"item": "Widget", "received": "10", "bin": "A-01"}]}
    shown = card(b, "receive_purchase_order", **fields)
    assert lines(shown, "Widget @ A-01") == [["Widget @ A-01", "10 put away into bin A-01, 70 unit there after"]]
    approved(b, "receive_purchase_order", **fields)
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D("70"), "B-01": D("0"), "unassigned": D("40")}
    b.verify()


def test_only_the_accepted_goods_go_into_the_bin(b):
    number = ordered(b, "10")
    shown, _ = approved(b, "receive_purchase_order", order=number,
                        lines=[{"item": "Widget", "received": "10", "rejected": "4", "bin": "B-01"}])
    assert lines(shown, "Widget @ B-01") == [["Widget @ B-01", "6 put away into bin B-01, 6 unit there after"]]
    assert places(b, "Widget") == {"A-01": D("60"), "B-01": D("6"), "unassigned": D("40")}


def test_a_receipt_line_without_a_bin_leaves_its_goods_outside_bins(b):
    number = ordered(b, "10")
    shown, _ = approved(b, "receive_purchase_order", order=number, lines=[{"item": "Widget", "received": "10"}])
    assert not [line for line in shown.card["lines"] if "@" in line[0]]
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D("60"), "B-01": D("0"), "unassigned": D("50")}


def test_a_line_with_all_goods_rejected_never_reads_its_bin(b):
    number = ordered(b, "10")
    before = ledger_lines(b)
    shown, _ = approved(b, "receive_purchase_order", order=number,
                        lines=[{"item": "Widget", "received": "5", "rejected": "5", "bin": "Z-9"}])
    assert not [line for line in shown.card["lines"] if "@" in line[0] or "bin" in line[1]]
    assert ledger_lines(b) == before
    assert places(b, "Widget") == {"A-01": D("60"), "B-01": D("0"), "unassigned": D("40")}


def test_a_refusal_names_the_receipts_own_line(b):
    number = ordered(b, "10")
    no = refused(b, "receive_purchase_order", {"order": number, "lines": [
        {"line": 1, "received": "3", "rejected": "3"}, {"line": 1, "received": "2", "bin": "Z-9"}]})
    assert (no.code, no.data["field"], no.data["line"]) == ("bin_unknown", "lines.1.bin", 2)
    assert no.options == ["A-01", "B-01"]


def test_an_inactive_bin_is_refused_on_its_line(b):
    number = ordered(b, "10")
    approved(b, "rename_bin", warehouse="Main Warehouse", bin="B-01", active=False)
    no = refused(b, "receive_purchase_order", {"order": number, "lines": [
        {"item": "Widget", "received": "2", "bin": "B-01"}]})
    assert (no.code, no.data["field"], no.data["line"]) == ("bin_inactive", "lines.0.bin", 1)


def test_a_bin_field_holds_at_most_forty_characters():
    assert ReceiptLineInput(received="1", bin="B" * 40).bin == "B" * 40
    with pytest.raises(ValidationError):
        ReceiptLineInput(received="1", bin="B" * 41)
