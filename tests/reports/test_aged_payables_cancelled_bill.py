"""A cancelled bill is not in the list of what is owed to suppliers from the day of its cancel on.

On a day before the cancel the bill still stands and is listed; on the day of the cancel and after it, it is not.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-04-20"
SUPPLIER = "City Power"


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
            "name": "Cancelled Bill Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _aged(eng, owner, as_of):
    res = door.act(eng, "get_report", {"report": "aged_payables", "as_of": as_of}, owner)
    assert res["kind"] == "read", res
    return [(r["bill"], r["outstanding"]) for r in res["data"]["rows"]], res["data"]["total"]


def test_a_cancelled_bill_leaves_the_list_on_the_day_of_its_cancel(books):
    eng, owner = books
    number = _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": "2026-03-01", "due_date": "2026-03-31"})["data"]["number"]
    _approve(eng, owner, "cancel_bill", {"bill": number, "date": "2026-03-20"})
    assert _aged(eng, owner, "2026-03-19") == ([(number, "100.00")], "100.00")  # it stood then
    assert _aged(eng, owner, "2026-03-20") == ([], "0.00")
    assert _aged(eng, owner, "2026-04-20") == ([], "0.00")
