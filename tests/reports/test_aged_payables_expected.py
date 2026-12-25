"""Aged payables: a delivery without a bill is expected on its day plus the days of its supplier.

A delivery of 1 Mar from a supplier with 45 days is expected on 15 Apr, so on 10 Apr it is not late and on 20 Apr
it is 5 days late; its due day stays empty and the expected day is its own field. A supplier with no days counts
30. A delivery that a bill took over is due on the bill's due day, whatever the supplier's days are.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_stock import service as stock

TODAY = "2026-06-30"
SLOW = "Slow Pay Metals"
PLAIN = "Plain Terms Freight"
ITEM = "Copper Rod"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Expected Day Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SLOW, "payment_days": 45})
        _approve(eng, owner, "add_supplier", {"name": PLAIN})
        with eng.connect() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
        with eng.begin() as conn:
            ctx = company_ctx(conn, company_id=cid)
            stock.create_warehouse(ctx, "Main Warehouse", None, default=True)
            iid = new_id()
            conn.execute(m.item.insert().values(id=iid, company_id=cid, name=ITEM,
                                                unit="unit", standard_rate="10.00"))
            stock.make_stock_item(ctx, iid, "moving_average", None)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _receive(eng, owner, supplier, day="2026-03-01") -> str:
    return _approve(eng, owner, "record_goods_received", {
        "supplier": supplier, "lines": [{"item": ITEM, "quantity": "30", "rate": "10.00"}],
        "date": day, "settlement": "still_owed"})["data"]["number"]


def _aged(eng, owner, as_of):
    res = door.act(eng, "get_report", {"report": "aged_payables", "as_of": as_of}, owner)
    assert res["kind"] == "read", res
    return res


def test_a_delivery_is_not_late_before_the_expected_day(books):
    eng, owner = books
    number = _receive(eng, owner, SLOW)
    res = _aged(eng, owner, "2026-04-10")
    [row] = res["data"]["rows"]
    assert row["bill"] == number
    assert row["due_date"] is None
    assert row["expected_date"] == "2026-04-15"
    assert row["age_days"] == -5 and row["bucket"] == "current"
    assert res["data"]["buckets"]["current"] == "300.00" and res["data"]["buckets"]["1_30"] == "0.00"
    assert f"  {number} {SLOW} 300.00, no bill yet, payment expected 15 Apr 2026 (in 5 days)" in res["text"]


def test_a_delivery_is_late_after_the_expected_day(books):
    eng, owner = books
    number = _receive(eng, owner, SLOW)
    res = _aged(eng, owner, "2026-04-20")
    [row] = res["data"]["rows"]
    assert row["due_date"] is None and row["expected_date"] == "2026-04-15"
    assert row["age_days"] == 5 and row["bucket"] == "1_30"
    assert res["data"]["buckets"]["1_30"] == "300.00"
    assert f"  {number} {SLOW} 300.00, no bill yet, payment expected 15 Apr 2026, 5 days ago" in res["text"]
    # on the day itself it is not late yet
    today = _aged(eng, owner, "2026-04-15")["data"]["rows"][0]
    assert today["age_days"] == 0 and today["bucket"] == "current"


def test_a_supplier_without_days_counts_thirty(books):
    eng, owner = books
    _receive(eng, owner, PLAIN)
    on_time = _aged(eng, owner, "2026-03-31")["data"]["rows"][0]
    assert on_time["expected_date"] == "2026-03-31" and on_time["bucket"] == "current"
    late = _aged(eng, owner, "2026-04-02")["data"]["rows"][0]
    assert late["age_days"] == 2 and late["bucket"] == "1_30"
    assert "1 day ago" in _aged(eng, owner, "2026-04-01")["text"]


def test_a_delivery_that_a_bill_took_over_is_due_on_the_bill_day(books):
    eng, owner = books
    delivery = _receive(eng, owner, SLOW)
    bill = _approve(eng, owner, "record_bill", {
        "supplier": SLOW, "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": "2026-03-10", "due_date": "2026-04-04", "goods_received": delivery})["data"]["number"]
    res = _aged(eng, owner, "2026-04-20")
    [row] = res["data"]["rows"]
    assert row["bill"] == bill
    assert row["due_date"] == "2026-04-04" and "expected_date" not in row
    assert row["age_days"] == 16 and row["bucket"] == "1_30"
    assert f"  {bill} {SLOW}  300.00 16 days late (due 04 Apr 2026)" in res["text"]
    assert "no bill yet" not in res["text"]
    before = _aged(eng, owner, "2026-03-30")["data"]["rows"][0]
    assert before["due_date"] == "2026-04-04" and before["age_days"] == -5
