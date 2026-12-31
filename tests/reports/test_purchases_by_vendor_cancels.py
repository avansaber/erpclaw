"""purchases_by_vendor counts the cancel of a bill and a supplier credit with a minus, each on its own day.

The figures are those of the profit and loss: a bill that was cancelled and recorded again right counts once, a
bill with a full supplier credit counts nothing, and a cancel in a later month lowers that month only.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-10-01"
SUPPLIER = "Haulwell Freight"
ITEM = "Freight"
OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}
SEPTEMBER = {"kind": "from_to", "start": "2026-09-01", "end": "2026-09-30"}
YEAR = {"kind": "year", "year": 2026}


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
            "name": "Spend Count Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount, **more) -> str:
    fields = {"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}], **more}
    return _approve(eng, owner, "record_bill", fields)["data"]["number"]


def _cancel(eng, owner, bill, **more):
    _approve(eng, owner, "cancel_bill", {"bill": bill, **more})


def _spend(eng, owner, period):
    read = door.act(eng, "get_report", {"report": "purchases_by_vendor", "period": period}, owner)
    assert read["kind"] == "read", read
    return read["data"]


def _rows(data):
    return [(r["supplier"], r["billed"]) for r in data["rows"]]


def _profit_and_loss_expense(eng, owner, period) -> str:
    read = door.act(eng, "get_report", {"report": "profit_and_loss", "period": period}, owner)
    assert read["kind"] == "read", read
    return read["data"]["expense_total"]


def test_a_cancelled_bill_and_its_corrected_bill_count_as_the_corrected_bill(books):
    eng, owner = books
    wrong = _bill(eng, owner, "1000.00", reference="HF-1")
    _cancel(eng, owner, wrong)
    _bill(eng, owner, "100.00", reference="HF-1", corrects=wrong)
    data = _spend(eng, owner, OCTOBER)
    assert _rows(data) == [(SUPPLIER, "100.00")]
    assert data["total"] == "100.00"
    assert _profit_and_loss_expense(eng, owner, OCTOBER) == "100.00"


def test_a_bill_with_a_full_supplier_credit_is_no_spend(books):
    eng, owner = books
    _approve(eng, owner, "add_item", {"name": ITEM, "price": "100.00", "unit": "each", "kind": "service"})
    order = _approve(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-10-05",
        "lines": [{"item": ITEM, "quantity": "1", "rate": "100.00", "account": "Electricity"}]})["data"]["number"]
    bill = _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": ITEM, "quantity": "1", "order": order}]})["data"]["number"]
    assert _rows(_spend(eng, owner, OCTOBER)) == [(SUPPLIER, "100.00")]
    _approve(eng, owner, "record_supplier_credit", {"bill": bill, "lines": [{"item": ITEM, "quantity": "1"}]})
    data = _spend(eng, owner, OCTOBER)
    assert data["rows"] == []  # a supplier at 0.00 stays out of the list
    assert data["total"] == "0"


def test_a_cancel_in_a_later_month_lowers_that_month_only(books):
    eng, owner = books
    wrong = _bill(eng, owner, "1000.00", date="2026-09-10", reference="HF-2")
    assert _rows(_spend(eng, owner, SEPTEMBER)) == [(SUPPLIER, "1000.00")]
    _cancel(eng, owner, wrong)  # dated today, in October
    assert _rows(_spend(eng, owner, SEPTEMBER)) == [(SUPPLIER, "1000.00")]
    assert _rows(_spend(eng, owner, OCTOBER)) == [(SUPPLIER, "-1000.00")]
    assert _spend(eng, owner, YEAR)["rows"] == []
    assert _profit_and_loss_expense(eng, owner, SEPTEMBER) == "1000.00"
    assert _profit_and_loss_expense(eng, owner, OCTOBER) == "-1000.00"


def test_a_bill_cancelled_then_recorded_again_counts_once(books):
    eng, owner = books
    first = _bill(eng, owner, "250.00", reference="HF-3")
    _cancel(eng, owner, first)
    assert _spend(eng, owner, OCTOBER)["rows"] == []
    _bill(eng, owner, "250.00", reference="HF-3", corrects=first)
    data = _spend(eng, owner, OCTOBER)
    assert _rows(data) == [(SUPPLIER, "250.00")]
    assert data["total"] == "250.00"
