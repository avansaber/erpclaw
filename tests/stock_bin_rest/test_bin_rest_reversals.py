"""A reversal that lowers a warehouse's stock keeps the bins true: goods that went into a bin stay there, so the
reversal takes only the unassigned rest and is refused as `bin_required` while the rest is too small; once the goods
are moved out of the bin, it works. Goods received into a bin and reversed, a count that put goods into a bin and is
cancelled, and a purchase receipt whose goods were put into a bin and that is cancelled, each the same way.

The worked example: 100 widgets at 12.00 in Main Warehouse, all of them in bin A-01."""
from __future__ import annotations

from decimal import Decimal

from bin_rest_books import approved, binned, ledger_lines, places, receipt, refused, supplier

D = Decimal
WAY = "Move it out of the bin first, then reverse."


def said(qty: str) -> str:
    return (f"Widget in Main Warehouse is in bin A-01 ({qty} unit); only 0 unit are outside a bin. {WAY}")


def test_goods_received_into_a_bin_are_reversed_only_from_outside_the_bins(engine):
    b = binned(engine)
    supplier(b)
    _, out = approved(b, "record_goods_received", **receipt(quantity="10", bin="A-01"))
    assert places(b, "Widget") == {"A-01": D(110), "unassigned": D(0)}
    before = ledger_lines(b)
    no = refused(b, "reverse_goods_received", {"delivery": out.data["number"]})
    assert (no.code, str(no)) == ("bin_required", said("110"))
    assert ledger_lines(b) == before
    assert b.head("Widget", "Main Warehouse") == (D(110), D("1320.00"))

    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", from_bin="A-01")
    approved(b, "reverse_goods_received", delivery=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}
    b.verify()


def test_a_count_that_put_goods_into_a_bin_is_cancelled_only_from_outside_the_bins(engine):
    b = binned(engine)
    _, out = approved(b, "record_stock_count",
                      lines=[{"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "105"}])
    assert places(b, "Widget") == {"A-01": D(105), "unassigned": D(0)}
    before = ledger_lines(b)
    no = refused(b, "cancel_stock_movement", {"document": out.data["number"]})
    assert (no.code, str(no)) == ("bin_required", said("105"))
    assert ledger_lines(b) == before
    assert b.head("Widget", "Main Warehouse") == (D(105), D("1260.00"))

    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="5", from_bin="A-01")
    approved(b, "cancel_stock_movement", document=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}
    b.verify()


def test_a_purchase_receipt_put_into_a_bin_is_cancelled_only_from_outside_the_bins(engine):
    b = binned(engine)
    supplier(b)
    _, po = approved(b, "create_purchase_order", supplier="Elm Bearing Foundry", delivery_date="2026-11-20",
                     lines=[{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    _, got = approved(b, "receive_purchase_order", order=po.data["number"],
                      lines=[{"item": "Widget", "received": "10"}])
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(10)}
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", to_bin="A-01")
    before = ledger_lines(b)
    no = refused(b, "cancel_purchase_receipt", {"receipt": got.data["number"]})
    assert (no.code, str(no)) == ("bin_required", said("110"))
    assert ledger_lines(b) == before
    assert b.head("Widget", "Main Warehouse") == (D(110), D("1320.00"))

    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="10", from_bin="A-01")
    approved(b, "cancel_purchase_receipt", receipt=got.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}
    b.verify()
