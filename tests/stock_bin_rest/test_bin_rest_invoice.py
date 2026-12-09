"""An invoice that issues stock takes only the unassigned rest, as a delivery does: with every widget in bin A-01 it
is refused as `bin_required`, naming the way an invoice has (it cannot pick), and writes nothing."""
from __future__ import annotations

from decimal import Decimal

from bin_rest_books import binned, ledger_lines, places, refused, stock_lines

D = Decimal


def test_an_invoice_that_issues_goods_all_in_a_bin_is_refused(engine):
    b = binned(engine)
    before = ledger_lines(b)
    no = refused(b, "create_invoice", {"customer": "Acme Corporation",
                                       "items": [{"item": "Widget", "quantity": "30", "rate": "20.00"}]})
    assert (no.code, str(no)) == ("bin_required", "Widget in Main Warehouse is in bin A-01 (100 unit); only 0 unit "
                                                  "are outside a bin. Move it out of the bin first, then make the "
                                                  "invoice.")
    assert ledger_lines(b) == before
    assert stock_lines(b, "sales_invoice") == 0
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}
