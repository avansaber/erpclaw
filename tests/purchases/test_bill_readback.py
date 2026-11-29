"""record_bill's read-back shows the stored outstanding.

The read-back by operation key (`find_bill_by_key`) reads what is still owed
on the bill from its payable items, as list_bills does, never the bill's
total. Made-up books only.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
BILL_DATE = "2026-11-05"
SUPPLIER = "Berlin Parts"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Read Back Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount, currency=None, fx=None, submit=True):
    fields = {"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
              "date": BILL_DATE}
    if currency is not None:
        fields["currency"] = currency
        fields["rate"] = fx
    if not submit:
        fields["submit"] = False
    return _play(eng, owner, "record_bill", fields)[1]


def _read_back(eng, number):
    with eng.connect() as conn:
        key = conn.execute(select(t.purchase_bill.c.operation_key).where(
            t.purchase_bill.c.number == number)).scalar_one()
        return REGISTRY.contracts["record_bill"].find_by_operation_key(company_ctx(conn), key)


def _amounts(result):
    return [(a.what, a.value, a.currency) for a in result.amounts]


def test_home_read_back_after_a_part_payment(books):
    """The review's example: bill 110.00, 60.00 paid; main said outstanding 110.00."""
    eng, owner = books
    posted = _bill(eng, owner, "110.00")
    number = posted["data"]["number"]
    fresh = _read_back(eng, number)
    assert fresh.text == posted["text"]
    assert _amounts(fresh) == [("total", "110.00", "USD"), ("outstanding", "110.00", "USD")]
    _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "60.00", "date": TODAY})
    again = _read_back(eng, number)
    assert again.text == posted["text"]
    assert _amounts(again) == [("total", "110.00", "USD"), ("outstanding", "50.00", "USD")]


def test_foreign_read_back_after_a_part_payment(books):
    """100.00 EUR at 1.1 (110.00 books), 40.00 EUR paid: 66.00 USD still owed."""
    eng, owner = books
    posted = _bill(eng, owner, "100.00", "EUR", "1.1")
    number = posted["data"]["number"]
    _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "40.00", "currency": "EUR",
                                       "rate": "1.1", "date": TODAY})
    again = _read_back(eng, number)
    assert again.text == posted["text"]
    assert again.data == posted["data"]
    assert _amounts(again) == [("total", "110.00", "USD"), ("outstanding", "66.00", "USD")]


def test_paid_bill_reads_back_nothing_owed(books):
    eng, owner = books
    posted = _bill(eng, owner, "110.00")
    _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "110.00", "date": TODAY})
    assert _amounts(_read_back(eng, posted["data"]["number"])) == [
        ("total", "110.00", "USD"), ("outstanding", "0.00", "USD")]


def test_draft_reads_back_nothing_owed(books):
    eng, owner = books
    posted = _bill(eng, owner, "110.00", submit=False)
    assert _amounts(_read_back(eng, posted["data"]["number"])) == [
        ("total", "110.00", "USD"), ("outstanding", "0.00", "USD")]
