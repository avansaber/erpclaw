"""The purchase order status report through the door, on fresh made-up books: the worked example, the paid
value of a two-line bill shared so that it adds up, and the order it needs."""
from __future__ import annotations

from decimal import Decimal

import pytest

from purchase_report_books import (BOARD, ELM, WIRE, amounts, bill, order, pay, receive, refused, report,
                                   setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_one_line_ordered_received_billed_and_part_paid(books):
    eng, owner = books
    number = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, number, [(BOARD, "6")])
    bill(eng, owner, ELM, [(BOARD, "6", "30.00", number, receipt)])
    pay(eng, owner, ELM, "60.00")
    out = report(eng, owner, "purchase_order_status", order=number)
    assert out["data"] == {"report": "purchase_order_status", "order": "PO-2026-00001", "count": 1, "rows": [{
        "order": "PO-2026-00001", "line": 1, "item": BOARD, "ordered": "10", "ordered_value": "300.00",
        "received": "6", "received_value": "180.00", "billed": "6", "billed_value": "180.00",
        "paid_value": "60.00"}]}
    of = "PO-2026-00001 line 1"
    assert amounts(out) == [("ordered_value", of, "300.00"), ("received_value", of, "180.00"),
                            ("billed_value", of, "180.00"), ("paid_value", of, "60.00")]


def test_a_two_line_bill_shares_its_paid_amount_so_the_shares_add_up(books):
    eng, owner = books
    number = order(eng, owner, ELM, [(BOARD, "5", "30.00"), (WIRE, "10", "15.00")])
    receipt = receive(eng, owner, number, [(BOARD, "5"), (WIRE, "10")])
    bill(eng, owner, ELM, [(BOARD, "5", "30.00", number, receipt), (WIRE, "10", "15.00", number, receipt)])
    pay(eng, owner, ELM, "100.01")
    out = report(eng, owner, "purchase_order_status", order=number)
    rows = out["data"]["rows"]
    assert [(r["line"], r["billed_value"], r["paid_value"]) for r in rows] == [
        (1, "150.00", "50.01"), (2, "150.00", "50.00")]
    assert sum(Decimal(r["paid_value"]) for r in rows) == Decimal("100.01")
    assert ("paid_value", f"{number} line 2", "50.00") in amounts(out)


def test_a_line_not_yet_billed_reads_nothing_paid(books):
    eng, owner = books
    number = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    out = report(eng, owner, "purchase_order_status", order=number)
    assert out["data"]["rows"] == [{
        "order": number, "line": 1, "item": BOARD, "ordered": "10", "ordered_value": "300.00",
        "received": "0", "received_value": "0.00", "billed": "0", "billed_value": "0.00", "paid_value": "0.00"}]


def test_without_an_order_the_report_asks_for_one(books):
    eng, owner = books
    out = refused(eng, owner, "purchase_order_status")
    assert (out["code"], out["text"], out["field"]) == ("order_missing", "Name the order.", "order")


def test_an_unknown_order_is_refused_with_the_newest_orders(books):
    eng, owner = books
    order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    out = refused(eng, owner, "purchase_order_status", order="PO-2026-00099")
    assert out["code"] == "order_unknown"
    assert "PO-2026-00001" in out["text"]
