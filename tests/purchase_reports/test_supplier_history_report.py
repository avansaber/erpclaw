"""The purchases-by-supplier report through the door, on fresh made-up books: the worked example, the
supplier filter, and an opening bill brought in from earlier books left out of what is billed and paid."""
from __future__ import annotations

import pytest

from move_in_support import hold_csv
from purchase_report_books import (BOARD, CITY, ELM, WIRE, amounts, bill, order, pay, posted, receive, report,
                                   setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")

OPEN_BILLS = ("supplier,old_number,original_date,due_date,open_amount\n"
              f"{ELM},B-771,2025-12-15,2026-01-14,100.00\n")
BILL_MAP = {"supplier": "supplier", "old_number": "old_number", "original_date": "original_date",
            "due_date": "due_date", "open_amount": "open_amount"}


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _elm_paid_city_owed(eng, owner) -> None:
    first = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, first, [(BOARD, "10")])
    bill(eng, owner, ELM, [(BOARD, "10", "30.00", first, receipt)])
    pay(eng, owner, ELM, "300.00")
    second = order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    receipt = receive(eng, owner, second, [(WIRE, "4")])
    bill(eng, owner, CITY, [(WIRE, "4", "18.00", second, receipt)])


def test_each_supplier_by_name_with_ordered_billed_and_paid(books):
    eng, owner = books
    _elm_paid_city_owed(eng, owner)
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"] == {"report": "supplier_purchase_history", "count": 2, "rows": [
        {"supplier": CITY, "ordered": "72.00", "billed": "72.00", "paid": "0.00"},
        {"supplier": ELM, "ordered": "300.00", "billed": "300.00", "paid": "300.00"}]}
    assert sorted(amounts(out)) == sorted([
        ("ordered", ELM, "300.00"), ("billed", ELM, "300.00"), ("paid", ELM, "300.00"),
        ("ordered", CITY, "72.00"), ("billed", CITY, "72.00"), ("paid", CITY, "0.00")])


def test_the_supplier_filter_keeps_one_row(books):
    eng, owner = books
    _elm_paid_city_owed(eng, owner)
    out = report(eng, owner, "supplier_purchase_history", supplier=CITY)
    assert out["data"]["rows"] == [{"supplier": CITY, "ordered": "72.00", "billed": "72.00", "paid": "0.00"}]
    assert amounts(out) == [("ordered", CITY, "72.00"), ("billed", CITY, "72.00"), ("paid", CITY, "0.00")]


def test_an_opening_bill_is_not_billed_but_what_is_paid_on_it_is_paid(books):
    eng, owner = books
    hold_csv(eng, "owner", "bills.csv", OPEN_BILLS.encode())
    made = posted(eng, owner, "import_movein_open_bills", {
        "file": "bills.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)})
    assert made["data"]["count"] == 1
    number = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, number, [(BOARD, "10")])
    bill(eng, owner, ELM, [(BOARD, "10", "30.00", number, receipt)])
    pay(eng, owner, ELM, "150.00")  # oldest first: 100.00 on the opening bill, 50.00 on the order's bill
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{"supplier": ELM, "ordered": "300.00", "billed": "300.00", "paid": "150.00",
                                    "paid_on_old_bills": "100.00"}]
    assert "    of it 100.00 on old bills" in out["text"]
    status = report(eng, owner, "purchase_order_status", order=number)
    assert status["data"]["rows"][0]["paid_value"] == "50.00"


def test_no_orders_and_no_bills_read_no_rows(books):
    eng, owner = books
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"] == {"report": "supplier_purchase_history", "count": 0, "rows": []}
    assert out["amounts"] == []
