"""The purchases-by-supplier report counts every payment that stands: on old bills, on bills of the books, on
deliveries without a bill, and a delivery that was paid at once. Two lines name the part on old bills and the
part on deliveries without a bill."""
from __future__ import annotations

import pytest

from move_in_support import hold_csv
from purchase_report_books import BOARD, ELM, WIRE, amounts, bill, order, pay, posted, receive, report, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")

OPEN_BILLS = ("supplier,old_number,original_date,due_date,open_amount\n"
              f"{ELM},B-771,2025-12-15,2026-01-14,1200.00\n")
BILL_MAP = {"supplier": "supplier", "old_number": "old_number", "original_date": "original_date",
            "due_date": "due_date", "open_amount": "open_amount"}


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _delivery(eng, owner, quantity: str, rate: str, **fields) -> str:
    out = posted(eng, owner, "record_goods_received", {
        "supplier": ELM, "lines": [{"item": WIRE, "quantity": quantity, "rate": rate}], **fields})
    return out["data"]["number"]


def test_every_payment_that_stands_is_paid_with_its_parts_named(books):
    eng, owner = books
    hold_csv(eng, "owner", "bills.csv", OPEN_BILLS.encode())
    made = posted(eng, owner, "import_movein_open_bills", {
        "file": "bills.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)})
    assert made["data"]["count"] == 1
    _delivery(eng, owner, "5", "10.00", date="2026-11-01", settlement="still_owed")  # 50.00, owed, paid later
    first = order(eng, owner, ELM, [(BOARD, "10", "10.00")])
    bill(eng, owner, ELM, [(BOARD, "10", "10.00", first, receive(eng, owner, first, [(BOARD, "10")]))])  # 100.00
    _delivery(eng, owner, "2", "10.00", paid_from="Bank", settlement="paid_now")  # 20.00 at once
    gone = _delivery(eng, owner, "7", "5.00", paid_from="Bank", settlement="paid_now")  # 35.00 at once
    pay(eng, owner, ELM, "1200.00")  # the oldest first: the old bill
    pay(eng, owner, ELM, "50.00")  # the next oldest: the delivery
    pay(eng, owner, ELM, "100.00")  # the bill
    posted(eng, owner, "reverse_goods_received", {"delivery": gone})  # taken back: it stands no more
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{
        "supplier": ELM, "ordered": "100.00", "billed": "100.00", "paid": "1370.00",
        "paid_on_old_bills": "1200.00", "paid_on_deliveries": "70.00"}]
    assert "    of it 1,200.00 on old bills" in out["text"]
    assert "    of it 70.00 on deliveries without a bill" in out["text"]
    assert amounts(out) == [
        ("ordered", ELM, "100.00"), ("billed", ELM, "100.00"), ("paid", ELM, "1370.00"),
        ("paid", f"{ELM} on old bills", "1200.00"), ("paid", f"{ELM} on deliveries without a bill", "70.00")]


def test_a_supplier_with_payments_only_is_on_the_list(books):
    eng, owner = books
    _delivery(eng, owner, "3", "10.00", paid_from="Bank", settlement="paid_now")
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{"supplier": ELM, "ordered": "0.00", "billed": "0.00", "paid": "30.00",
                                    "paid_on_deliveries": "30.00"}]


def test_every_delivery_paid_at_once_counts_past_the_fiftieth(books):
    eng, owner = books
    for _ in range(51):
        _delivery(eng, owner, "1", "10.00", paid_from="Bank", settlement="paid_now")
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{"supplier": ELM, "ordered": "0.00", "billed": "0.00", "paid": "510.00",
                                    "paid_on_deliveries": "510.00"}]
