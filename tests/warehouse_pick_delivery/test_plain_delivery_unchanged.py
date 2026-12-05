"""A delivery without a pick takes only the warehouse's stock outside its bins: with every widget in bin A-01 it is
refused as `bin_required`, naming the bin and the way out, and leaves the stock, bin A-01 and the pick list of the order
as they were. With some widgets outside the bin, its card shows no pick rows and it issues from that rest."""
from __future__ import annotations

from decimal import Decimal

from pick_delivery_books import (approved, bin_stock, binned, deliver, figures, ledger_lines, lines, order, pick,
                                 pick_row, refused)


def test_a_delivery_without_a_pick_of_goods_all_in_a_bin_is_refused(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "30"))
    pick(b, number)
    before = ledger_lines(b)
    no = refused(b, "deliver_order", {"order": number})
    assert (no.code, str(no)) == ("bin_required", "Widget in Main Warehouse is in bin A-01 (100 unit); only 0 unit "
                                                  "are outside a bin. Deliver it with a pick list, or move it out of "
                                                  "the bin first.")
    assert ledger_lines(b) == before
    assert b.head("Widget", "Main Warehouse") == (Decimal(100), Decimal("1200.00"))
    assert bin_stock(b)[0] == ("bin_qty", "Main Warehouse | A-01 | Widget", "100")
    assert pick_row(b, "PK-2026-00001")["status"] == "open"


def test_a_delivery_without_a_pick_shows_and_moves_what_it_did_from_outside_the_bin(engine):
    b = binned(engine)
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="30", from_bin="A-01")
    number = order(b, "Acme Corporation", ("Widget", "30"))
    pick(b, number)
    shown, out = deliver(b, number)
    labels = [label for label, _ in shown.card["lines"]]
    assert labels[labels.index("Order"):] == ["Order", "Customer", "Deliver", "From", "Cost", "Date"]
    assert lines(shown, "From", "Cost") == [["From", "Main Warehouse (100 on hand)"],
                                            ["Cost", "Cost of goods sold 360.00 USD"]]
    assert figures(shown) == {"Cost": ["360.00"]}
    assert out.data == {"number": "DN-2026-00001", "order": "SO-2026-00001", "status": "delivered"}
    assert b.head("Widget", "Main Warehouse") == (Decimal(70), Decimal("840.00"))
    assert bin_stock(b)[0] == ("bin_qty", "Main Warehouse | A-01 | Widget", "70")
    assert pick_row(b, "PK-2026-00001")["status"] == "open"
