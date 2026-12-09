"""The words of the bin rule where goods leave or come back without a bin. An issue refused as `bin_required` names
the way its voucher has: a delivery a pick list or a move out of the bin, an invoice a move out of the bin first. On
stock's own cancel cards, where bins of the warehouse hold the item, a reversal that gives goods back says they go
back to the stock outside bins, and one that takes goods out says they leave it and the bins keep what they hold.

The worked example: 100 widgets at 12.00 in Main Warehouse, all of them in bin A-01."""
from __future__ import annotations

from decimal import Decimal

import pytest

from bins_in_out_books import approved, books, card, lines, places
from rule_books import DAY, receipt

from erpclaw_core.common import Refusal
from erpclaw_stock import IssueIn, preview_issue

D = Decimal
BACK = "The goods go back to stock outside bins."
LEAVE = "The goods leave stock outside bins; the bins keep what they hold."


def _issue_refused(b, voucher_type: str) -> Refusal:
    inp = IssueIn.model_validate({"voucher_type": voucher_type, "voucher": "preview", "posting_date": DAY.isoformat(),
                                  "lines": [{"item": b.ids["Widget"], "warehouse": b.ids["Main Warehouse"],
                                             "qty": "3"}]})
    with b.engine.connect() as conn, pytest.raises(Refusal) as caught:
        preview_issue(b.ctx(conn), inp)
    return caught.value


@pytest.mark.parametrize(("voucher_type", "way"), [
    ("sales_invoice", "Move it out of the bin first, then make the invoice."),
    ("sales_delivery", "Deliver it with a pick list, or move it out of the bin first."),
])
def test_an_issue_names_the_way_its_voucher_has(engine, voucher_type, way):
    b = books(engine, ("A-01", "100"))
    no = _issue_refused(b, voucher_type)
    assert (no.code, str(no)) == ("bin_required", "Widget in Main Warehouse is in bin A-01 (100 unit); only 0 unit "
                                                  f"are outside a bin. {way}")


def test_a_cancelled_write_off_says_the_goods_go_back_outside_bins(engine):
    b = books(engine, ("A-01", "100"))
    _, out = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse", bin="A-01")
    shown = card(b, "cancel_stock_movement", document=out.data["number"])
    assert lines(shown, "Bins") == [["Bins", BACK]]
    approved(b, "cancel_stock_movement", document=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("95"), "B-01": D("0"), "unassigned": D("5")}


def test_a_cancelled_count_gain_says_the_goods_leave_outside_bins(engine):
    b = books(engine, ("A-01", "100"))
    _, out = approved(b, "record_stock_count",
                      lines=[{"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "105"}])
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="5", from_bin="A-01")
    shown = card(b, "cancel_stock_movement", document=out.data["number"])
    assert lines(shown, "Bins") == [["Bins", LEAVE]]
    approved(b, "cancel_stock_movement", document=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("100"), "B-01": D("0"), "unassigned": D("0")}


def test_reversed_goods_received_say_the_goods_leave_outside_bins(engine):
    b = books(engine, ("A-01", "100"))
    _, out = approved(b, "record_goods_received", **receipt(quantity="10", bin="A-01"))
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", from_bin="A-01")
    shown = card(b, "reverse_goods_received", delivery=out.data["number"])
    assert lines(shown, "Bins") == [["Bins", LEAVE]]
    approved(b, "reverse_goods_received", delivery=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("100"), "B-01": D("0"), "unassigned": D("0")}


def test_a_cancel_card_says_nothing_of_bins_where_no_bin_holds_the_item(engine):
    b = books(engine)
    _, out = approved(b, "write_off_stock", item="Widget", quantity="5", warehouse="Main Warehouse")
    shown = card(b, "cancel_stock_movement", document=out.data["number"])
    assert lines(shown, "Bins") == []
