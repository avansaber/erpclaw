"""The received-not-billed report through the door, on fresh made-up books: the worked example before and
after the bill, its filters, and its total against the balance of 2300 after receipts, returns before and
after a bill, a bill above the order price and a supplier credit."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_purchases import match
from purchase_report_books import (BOARD, CITY, ELM, WIRE, amounts, balance_2300, bill, order, posted, receive,
                                   report, send_back, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_six_received_wait_for_their_bill_then_read_empty(books):
    eng, owner = books
    number = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, number, [(BOARD, "6")])
    out = report(eng, owner, "received_not_billed")
    assert out["data"] == {"report": "received_not_billed", "count": 1, "total": "180.00", "rows": [
        {"order": "PO-2026-00001", "line": 1, "item": BOARD, "received": "6", "billed": "0", "rest": "180.00"}]}
    assert amounts(out) == [("rest", None, "180.00"), ("rest", "PO-2026-00001 line 1", "180.00")]
    bill(eng, owner, ELM, [(BOARD, "6", "30.00", number, receipt)])
    out = report(eng, owner, "received_not_billed")
    assert out["data"] == {"report": "received_not_billed", "count": 0, "total": "0.00", "rows": []}
    assert amounts(out) == [("rest", None, "0.00")]
    assert balance_2300(eng) == 0


def test_the_supplier_and_order_filters(books):
    eng, owner = books
    first = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receive(eng, owner, first, [(BOARD, "10")])
    second = order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    receive(eng, owner, second, [(WIRE, "4")])
    assert report(eng, owner, "received_not_billed")["data"]["total"] == "372.00"
    by_supplier = report(eng, owner, "received_not_billed", supplier=CITY)
    assert [(r["order"], r["rest"]) for r in by_supplier["data"]["rows"]] == [(second, "72.00")]
    by_order = report(eng, owner, "received_not_billed", order=first)
    assert [(r["order"], r["rest"]) for r in by_order["data"]["rows"]] == [(first, "300.00")]
    assert amounts(by_order) == [("rest", None, "300.00"), ("rest", f"{first} line 1", "300.00")]
    assert report(eng, owner, "received_not_billed", order=first, supplier=CITY)["data"]["count"] == 0


def test_the_total_equals_the_2300_balance_after_returns_a_bill_above_the_order_price_and_a_credit(books,
                                                                                                    monkeypatch):
    eng, owner = books
    wider = match.read_settings

    def ten_percent(ctx):
        return {**wider(ctx), "price_pct": Decimal("10")}

    monkeypatch.setattr(match, "read_settings", ten_percent)
    # 10 received, 4 sent back before the bill, the 6 kept billed: nothing waits
    first = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, first, [(BOARD, "10")])
    send_back(eng, owner, receipt, BOARD, "4")
    bill(eng, owner, ELM, [(BOARD, "6", "30.00", first, receipt)])
    # 4 received, none billed: 72.00 waits
    second = order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    receive(eng, owner, second, [(WIRE, "4")])
    # 10 received, billed at 33.00 (the gap to 5220), then 2 sent back: 60.00 the other way
    third = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, third, [(BOARD, "10")])
    billed = bill(eng, owner, ELM, [(BOARD, "10", "33.00", third, receipt)])
    send_back(eng, owner, receipt, BOARD, "2")
    out = report(eng, owner, "received_not_billed")
    assert [(r["order"], r["received"], r["billed"], r["rest"]) for r in out["data"]["rows"]] == [
        (second, "4", "0", "72.00"), (third, "8", "10", "-60.00")]
    assert out["data"]["total"] == "12.00"
    assert Decimal(out["data"]["total"]) == balance_2300(eng)
    # the supplier credits 1 of the 2 sent back: its clearing, 30.00 of the bill's 300.00, comes back on 2300
    posted(eng, owner, "record_supplier_credit", {"bill": billed, "lines": [{"item": BOARD, "quantity": "1"}]})
    out = report(eng, owner, "received_not_billed")
    assert [(r["order"], r["received"], r["billed"], r["rest"]) for r in out["data"]["rows"]] == [
        (second, "4", "0", "72.00"), (third, "8", "9", "-30.00")]
    assert out["data"]["total"] == "42.00"
    assert Decimal(out["data"]["total"]) == balance_2300(eng)
    assert ("rest", f"{third} line 1", "-30.00") in amounts(out)
