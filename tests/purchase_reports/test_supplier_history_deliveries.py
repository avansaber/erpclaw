"""The purchases-by-supplier report names the deliveries that are still owed and have no bill."""
from __future__ import annotations

import pytest

from purchase_report_books import CITY, ELM, WIRE, amounts, pay, posted, report, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _delivery(eng, owner, supplier: str, quantity: str, rate: str) -> str:
    out = posted(eng, owner, "record_goods_received", {
        "supplier": supplier, "settlement": "still_owed",
        "lines": [{"item": WIRE, "quantity": quantity, "rate": rate}]})
    return out["data"]["number"]


def test_one_delivery_without_a_bill_has_its_line_and_its_two_figures(books):
    eng, owner = books
    _delivery(eng, owner, ELM, "4", "18.00")
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [{
        "supplier": ELM, "ordered": "0.00", "billed": "0.00", "paid": "0.00",
        "deliveries_without_a_bill": 1, "owed_on_deliveries": "72.00"}]
    assert out["text"].splitlines() == [
        "Purchases by supplier: 1 supplier.",
        f"  {ELM}: ordered 0.00, billed 0.00, paid 0.00",
        "    and 1 delivery without a bill, 72.00 still owed"]
    assert amounts(out) == [("ordered", ELM, "0.00"), ("billed", ELM, "0.00"), ("paid", ELM, "0.00"),
                            ("outstanding", f"{ELM} on deliveries without a bill", "72.00")]


def test_two_deliveries_are_counted_together_and_nothing_is_billed(books):
    eng, owner = books
    _delivery(eng, owner, ELM, "4", "18.00")
    _delivery(eng, owner, ELM, "10", "5.50")
    out = report(eng, owner, "supplier_purchase_history")
    row = out["data"]["rows"][0]
    assert (row["billed"], row["deliveries_without_a_bill"], row["owed_on_deliveries"]) == ("0.00", 2, "127.00")
    assert out["text"].splitlines()[-1] == "    and 2 deliveries without a bill, 127.00 still owed"


def test_a_supplier_with_only_such_a_delivery_gets_a_row_and_the_others_keep_theirs(books):
    eng, owner = books
    _delivery(eng, owner, CITY, "2", "10.00")
    posted(eng, owner, "create_purchase_order", {
        "supplier": ELM, "delivery_date": "2026-11-20", "lines": [{"item": WIRE, "quantity": "3", "rate": "10.00"}]})
    out = report(eng, owner, "supplier_purchase_history")
    assert out["data"]["rows"] == [
        {"supplier": CITY, "ordered": "0.00", "billed": "0.00", "paid": "0.00",
         "deliveries_without_a_bill": 1, "owed_on_deliveries": "20.00"},
        {"supplier": ELM, "ordered": "30.00", "billed": "0.00", "paid": "0.00"}]
    only = report(eng, owner, "supplier_purchase_history", supplier=ELM)
    assert only["data"]["rows"] == [{"supplier": ELM, "ordered": "30.00", "billed": "0.00", "paid": "0.00"}]
    assert "without a bill" not in only["text"]


def test_a_delivery_taken_over_by_a_bill_or_paid_in_full_has_no_line(books):
    eng, owner = books
    receipt = _delivery(eng, owner, ELM, "4", "18.00")
    posted(eng, owner, "record_bill", {
        "supplier": ELM, "lines": [{"account": "Electricity", "amount": "72.00"}], "goods_received": receipt})
    paid = _delivery(eng, owner, CITY, "1", "10.00")
    pay(eng, owner, CITY, "10.00")
    assert paid
    out = report(eng, owner, "supplier_purchase_history")
    assert all("deliveries_without_a_bill" not in r for r in out["data"]["rows"])
    assert "still owed" not in out["text"]
