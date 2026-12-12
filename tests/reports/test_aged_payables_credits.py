"""Aged payables takes supplier credits off what is owed.

A bill of 1,000.00 with a credit of 200.00 shows 800.00, and the total
matches what the payable account holds. A credit dated after the report
date does not count yet. The part of a credit that no counted item took
is a row of its own, below zero.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.payable_tables import supplier_payable

ORDER_DAY = "2026-11-01"
TODAY = "2026-11-15"
SUPPLIER = "City Power"
OTHER = "Elm Bearing Foundry"
ITEM = "Freight"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", ORDER_DAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Payables Credits Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {
            "name": ITEM, "price": "100.00", "unit": "each", "kind": "service"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _order_and_bill(eng, owner) -> tuple[str, str]:
    order = _approve(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": "10", "rate": "100.00",
                   "account": "Electricity"}]})["data"]["number"]
    bill = _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "10", "order": order}]})["data"]["number"]
    return order, bill


def _credit(eng, owner, bill, quantity="2", day="2026-11-10") -> str:
    return _approve(eng, owner, "record_supplier_credit", {
        "bill": bill, "lines": [{"item": ITEM, "quantity": quantity}],
        "date": day})["data"]["number"]


def _aged(eng, owner, as_of=None, supplier=None):
    fields = {"report": "aged_payables"}
    if as_of is not None:
        fields["as_of"] = as_of
    if supplier is not None:
        fields["supplier"] = supplier
    res = door.act(eng, "get_report", fields, owner)
    assert res["kind"] == "read", res
    return res


def _metric(eng, owner, supplier=None):
    fields = {"metric": "payables"}
    if supplier is not None:
        fields["supplier"] = supplier
    res = door.act(eng, "get_metric", fields, owner)
    assert res["kind"] == "read", res
    return res


def _stored_outstanding(eng, bill_number):
    with eng.connect() as conn:
        row = conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == bill_number)).mappings().one()
        return row["functional_outstanding"]


def test_a_credit_lowers_the_bill(books, monkeypatch):
    eng, owner = books
    _order, bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _credit(eng, owner, bill)
    res = _aged(eng, owner)
    assert [(r["bill"], r["outstanding"]) for r in res["data"]["rows"]] == [(bill, "800.00")]
    assert res["data"]["total"] == "800.00"
    assert _metric(eng, owner)["data"]["value"] == "800.00"
    assert format(_stored_outstanding(eng, bill), "f") == "800.00"


def test_a_credit_after_the_date_does_not_count_yet(books, monkeypatch):
    eng, owner = books
    _order, bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _credit(eng, owner, bill)
    early = _aged(eng, owner, "2026-11-05")
    assert [(r["bill"], r["outstanding"]) for r in early["data"]["rows"]] == [(bill, "1000.00")]
    assert early["data"]["total"] == "1000.00"
    on_day = _aged(eng, owner, "2026-11-10")
    assert [(r["bill"], r["outstanding"]) for r in on_day["data"]["rows"]] == [(bill, "800.00")]
    assert on_day["data"]["total"] == "800.00"


def test_a_credit_rest_is_a_row_below_zero(books, monkeypatch):
    eng, owner = books
    _order, bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _approve(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "900.00", "date": "2026-11-05"})
    number = _credit(eng, owner, bill)
    res = _aged(eng, owner)
    assert [r["bill"] for r in res["data"]["rows"]] == [number]
    (row,) = res["data"]["rows"]
    assert row["kind"] == "unallocated_credit"
    assert row["outstanding"] == "-100.00"
    assert res["data"]["total"] == "-100.00"
    assert _metric(eng, owner)["data"]["value"] == "-100.00"
    assert "  PCN-2026-00001 City Power  -100.00 unallocated credit from 10 Nov 2026" in res["text"]
    before = _aged(eng, owner, "2026-11-07")
    assert [(r["bill"], r["outstanding"]) for r in before["data"]["rows"]] == [(bill, "100.00")]
    assert all("kind" not in r or r["kind"] != "unallocated_credit" for r in before["data"]["rows"])


def test_the_supplier_filter_keeps_other_credits_out(books, monkeypatch):
    eng, owner = books
    _order, bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _credit(eng, owner, bill)
    _approve(eng, owner, "add_supplier", {"name": OTHER})
    other_bill = _approve(eng, owner, "record_bill", {
        "supplier": OTHER, "lines": [{"account": "Electricity", "amount": "50.00"}],
        "date": "2026-11-12"})["data"]["number"]
    city = _aged(eng, owner, supplier=SUPPLIER)
    assert [(r["bill"], r["outstanding"]) for r in city["data"]["rows"]] == [(bill, "800.00")]
    assert city["data"]["total"] == "800.00"
    elm = _aged(eng, owner, supplier=OTHER)
    assert [(r["bill"], r["outstanding"]) for r in elm["data"]["rows"]] == [(other_bill, "50.00")]
    assert elm["data"]["total"] == "50.00"
    assert all("kind" not in r or r["kind"] != "unallocated_credit" for r in elm["data"]["rows"])


def test_a_credit_that_spills_lowers_the_other_item(books, monkeypatch):
    eng, owner = books
    _order, bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _approve(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "900.00", "date": "2026-11-05"})
    # The opening comes after the payment, so the payment settles the bill
    # alone and the credit spills from the bill onto the opening item.
    _approve(eng, owner, "record_opening_position", {
        "supplier_lines": [{"supplier": SUPPLIER, "amount": "300.00"}]})
    _credit(eng, owner, bill)
    res = _aged(eng, owner)
    assert bill not in [r["bill"] for r in res["data"]["rows"]]
    assert all("kind" not in r or r["kind"] != "unallocated_credit" for r in res["data"]["rows"])
    assert [(r["outstanding"], r["source_type"]) for r in res["data"]["rows"]] == [("200.00", "opening")]
    assert res["data"]["total"] == "200.00"
    assert _metric(eng, owner)["data"]["value"] == "200.00"
