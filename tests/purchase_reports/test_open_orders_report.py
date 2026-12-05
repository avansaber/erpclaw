"""The open purchase orders report through the door, on fresh made-up books: the worked example of an
open, an untouched and a finished order, and its supplier, requester and age filters."""
from __future__ import annotations

import pytest

from purchase_report_books import (BOARD, CITY, ELM, HOUSING, TODAY, WIRE, amounts, bill, order, receive, report,
                                   setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")

ROW_ELM = {"order": "PO-2026-00001", "supplier": ELM, "status": "partly_received", "order_date": TODAY,
           "total": "300.00", "billed": "180.00", "open_value": "120.00"}
ROW_CITY = {"order": "PO-2026-00002", "supplier": CITY, "status": "submitted", "order_date": TODAY,
            "total": "72.00", "billed": "0.00", "open_value": "72.00"}


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _three_orders(eng, owner) -> None:
    """An Elm order part received and billed, an untouched City Power order, and a finished Elm order."""
    first = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, first, [(BOARD, "6")])
    bill(eng, owner, ELM, [(BOARD, "6", "30.00", first, receipt)])
    order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    third = order(eng, owner, ELM, [(HOUSING, "2", "66.00")])
    receipt = receive(eng, owner, third, [(HOUSING, "2")])
    bill(eng, owner, ELM, [(HOUSING, "2", "66.00", third, receipt)])


def test_open_orders_count_two_with_an_open_value_of_192(books):
    eng, owner = books
    _three_orders(eng, owner)
    out = report(eng, owner, "open_purchase_orders")
    assert out["data"] == {"report": "open_purchase_orders", "count": 2, "total": "192.00",
                           "rows": [ROW_ELM, ROW_CITY]}
    assert amounts(out) == [("open_value", None, "192.00"), ("open_value", "PO-2026-00001", "120.00"),
                            ("open_value", "PO-2026-00002", "72.00")]
    assert "PO-2026-00003" not in out["text"]


def test_the_supplier_filter_keeps_elm_alone(books):
    eng, owner = books
    _three_orders(eng, owner)
    out = report(eng, owner, "open_purchase_orders", supplier=ELM)
    assert out["data"] == {"report": "open_purchase_orders", "count": 1, "total": "120.00", "rows": [ROW_ELM]}
    assert amounts(out) == [("open_value", None, "120.00"), ("open_value", "PO-2026-00001", "120.00")]


def test_the_requester_filter_keeps_the_orders_that_person_asked_for(books):
    eng, owner = books
    order(eng, owner, ELM, [(BOARD, "10", "30.00")], requester="Dana Reyes")
    order(eng, owner, CITY, [(WIRE, "4", "18.00")], requester="Sam Ito")
    order(eng, owner, CITY, [(WIRE, "2", "18.00")])
    out = report(eng, owner, "open_purchase_orders", requester="dana reyes")
    assert [r["order"] for r in out["data"]["rows"]] == ["PO-2026-00001"]
    assert out["data"]["total"] == "300.00"


def test_old_days_keeps_only_orders_older_than_that_many_days(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-09-01")
    old = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    out = report(eng, owner, "open_purchase_orders", old_days=60)
    assert [(r["order"], r["order_date"]) for r in out["data"]["rows"]] == [(old, "2026-09-01")]
    assert amounts(out) == [("open_value", None, "300.00"), ("open_value", old, "300.00")]
    assert report(eng, owner, "open_purchase_orders", old_days=75)["data"]["count"] == 0
    assert report(eng, owner, "open_purchase_orders", old_days=74)["data"]["count"] == 1
    oldest_first = report(eng, owner, "open_purchase_orders")["data"]["rows"]
    assert [r["order"] for r in oldest_first] == [old, "PO-2026-00002"]


def test_no_open_orders_read_empty_with_a_total_of_zero(books):
    eng, owner = books
    out = report(eng, owner, "open_purchase_orders")
    assert out["data"] == {"report": "open_purchase_orders", "count": 0, "total": "0.00", "rows": []}
    assert amounts(out) == [("open_value", None, "0.00")]
