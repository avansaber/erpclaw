"""The purchases-by-supplier report counts the payments on a bill that took over a goods receipt's payable.

The bill's amount stays on the receipt's own payable item, which now carries the bill's number, so a payment
of the bill is allocated to that item. The report finds the item by the bill's number and supplier.
"""
from __future__ import annotations

import pytest

from purchase_report_books import CITY, WIRE, pay, posted, report, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_supplier_history_counts_payments_on_a_taken_receipt(books):
    eng, owner = books
    receipt = posted(eng, owner, "record_goods_received", {
        "supplier": CITY, "lines": [{"item": WIRE, "quantity": "4", "rate": "18.00"}],
        "settlement": "still_owed"})["data"]["number"]
    posted(eng, owner, "record_bill", {
        "supplier": CITY, "lines": [{"account": "Electricity", "amount": "72.00"}], "goods_received": receipt})
    pay(eng, owner, CITY, "72.00")
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{"supplier": CITY, "ordered": "0.00", "billed": "72.00", "paid": "72.00"}]
