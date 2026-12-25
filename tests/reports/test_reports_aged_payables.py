"""Aged payables through the door, on fresh made-up books."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "City Power"
AS_OF = "2026-03-31"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Payables Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _add_supplier(eng, owner, name):
    card = door.act(eng, "add_supplier", {"name": name}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _record_bill(eng, owner, supplier, amount, bill_date, due_date, submit=True):
    card = door.act(eng, "record_bill", {
        "supplier": supplier,
        "lines": [{"account": "Electricity", "amount": amount}],
        "date": bill_date, "due_date": due_date, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _pay(eng, owner, supplier, amount):
    card = door.act(eng, "pay_supplier", {"supplier": supplier, "amount": amount}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def _report(eng, owner, **fields):
    res = door.act(eng, "get_report", {"report": "aged_payables", **fields}, owner)
    assert res["kind"] == "read", res
    return res


def test_1_worked_example(books):
    eng, owner = books
    first = _record_bill(eng, owner, SUPPLIER, "250.00", "2026-02-01", "2026-03-01")
    second = _record_bill(eng, owner, SUPPLIER, "80.00", "2026-01-10", "2026-01-15")
    res = _report(eng, owner, as_of=AS_OF)
    assert res["text"] == (
        "330.00 owed at 31 Mar 2026: 250.00 1-30 days, 80.00 61-90 days.\n"
        f"  {second} {SUPPLIER}  80.00 75 days late (due 15 Jan 2026)\n"
        f"  {first} {SUPPLIER}  250.00 30 days late (due 01 Mar 2026)"
    )
    assert res["data"]["report"] == "aged_payables"
    assert res["data"]["as_of"] == AS_OF
    assert res["data"]["total"] == "330.00"
    assert res["data"]["buckets"] == {
        "current": "0.00", "1_30": "250.00", "31_60": "0.00",
        "61_90": "80.00", "over_90": "0.00"}
    assert res["data"]["rows"] == [
        {"supplier": SUPPLIER, "bill": second, "source_type": "supplier_bill",
         "due_date": "2026-01-15", "posting_date": "2026-01-10",
         "age_days": 75, "outstanding": "80.00", "bucket": "61_90"},
        {"supplier": SUPPLIER, "bill": first, "source_type": "supplier_bill",
         "due_date": "2026-03-01", "posting_date": "2026-02-01",
         "age_days": 30, "outstanding": "250.00", "bucket": "1_30"},
    ]
    assert res["data"]["subtotals"] == [{"supplier": SUPPLIER, "total": "330.00"}]
    assert res["data"]["total_row"] == {"supplier": "Total", "total": "330.00"}
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "owed", "330.00"),
        ("row", "1-30 days", "250.00"),
        ("row", "61-90 days", "80.00"),
        ("outstanding", second, "80.00"),
        ("outstanding", first, "250.00"),
    ]


def test_2_partly_paid_bill_shows_outstanding(books):
    eng, owner = books
    number = _record_bill(eng, owner, SUPPLIER, "100.00", "2026-02-10", "2026-03-10")
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "60.00",
                                          "date": "2026-03-15"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    res = _report(eng, owner, as_of=AS_OF)
    assert res["data"]["total"] == "40.00"
    assert res["data"]["buckets"]["1_30"] == "40.00"
    assert res["data"]["rows"] == [
        {"supplier": SUPPLIER, "bill": number, "source_type": "supplier_bill",
         "due_date": "2026-03-10", "posting_date": "2026-02-10",
         "age_days": 21, "outstanding": "40.00", "bucket": "1_30"},
    ]
    assert res["text"] == (
        "40.00 owed at 31 Mar 2026: 40.00 1-30 days.\n"
        f"  {number} {SUPPLIER}  40.00 21 days late (due 10 Mar 2026)"
    )
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "40.00",
                                          "date": "2026-03-20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    res = _report(eng, owner, as_of=AS_OF)
    assert res["data"]["rows"] == []
    assert res["data"]["total"] == "0.00"
    assert res["text"] == "Nobody owes anything."


def test_3_opening_and_delivery_beside_bills(books):
    eng, owner = books
    _add_supplier(eng, owner, "North Wind")
    card = door.act(eng, "record_opening_position", {
        "supplier_lines": [{"supplier": "North Wind", "amount": "120.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    opening_number = posted["data"]["number"]
    card = door.act(eng, "add_item", {"name": "Circuit Board", "price": "45.00",
                                     "unit": "each", "kind": "stock",
                                     "valuation_method": "fifo"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER, "date": "2026-03-05",
        "lines": [{"item": "Circuit Board", "quantity": "10", "rate": "20.00"}],
        "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    gr_number = posted["data"]["number"]
    bill_number = _record_bill(eng, owner, SUPPLIER, "50.00", "2026-03-01", "2026-03-20")

    res = _report(eng, owner, as_of=AS_OF)
    assert res["data"]["total"] == "370.00"
    # The delivery has no bill yet: it is expected 30 days after its day (the supplier has no days), so on
    # 31 Mar it is not late. Its due day stays empty.
    assert res["data"]["buckets"] == {
        "current": "200.00", "1_30": "50.00", "31_60": "0.00",
        "61_90": "0.00", "over_90": "120.00"}
    assert res["data"]["rows"] == [
        {"supplier": "North Wind", "bill": opening_number, "source_type": "opening",
         "due_date": None, "posting_date": "2025-01-01",
         "age_days": 454, "outstanding": "120.00", "bucket": "over_90"},
        {"supplier": SUPPLIER, "bill": bill_number, "source_type": "supplier_bill",
         "due_date": "2026-03-20", "posting_date": "2026-03-01",
         "age_days": 11, "outstanding": "50.00", "bucket": "1_30"},
        {"supplier": SUPPLIER, "bill": gr_number, "source_type": "stock_goods_received",
         "due_date": None, "expected_date": "2026-04-04", "posting_date": "2026-03-05",
         "age_days": -4, "outstanding": "200.00", "bucket": "current"},
    ]
    assert res["data"]["subtotals"] == [
        {"supplier": SUPPLIER, "total": "250.00"},
        {"supplier": "North Wind", "total": "120.00"},
    ]
    assert res["data"]["total_row"] == {"supplier": "Total", "total": "370.00"}

    only = _report(eng, owner, as_of=AS_OF, supplier="North Wind")
    assert only["data"]["total"] == "120.00"
    assert [r["bill"] for r in only["data"]["rows"]] == [opening_number]
    assert only["data"]["subtotals"] == [{"supplier": "North Wind", "total": "120.00"}]


def test_4_unknown_supplier_refuses(books):
    eng, owner = books
    res = door.act(eng, "get_report", {
        "report": "aged_payables", "supplier": "Nope Supplier Xyz"}, owner)
    assert res["kind"] == "refusal"
    assert res["code"] == "supplier_unknown"


def test_5_nothing_owed_says_nobody_owes(books):
    eng, owner = books
    _record_bill(eng, owner, SUPPLIER, "100.00", "2026-03-01", "2026-03-20", submit=False)
    res = _report(eng, owner, as_of=AS_OF)
    assert res["data"]["rows"] == []
    assert res["data"]["total"] == "0.00"
    assert res["text"] == "Nobody owes anything."
