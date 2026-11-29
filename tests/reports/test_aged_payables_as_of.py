"""Aged payables as of a date rebuilds each bill's open amount at that date.

A payment dated after the date does not count yet; a reversal dated on or before it undoes the
payment's allocations, one dated later does not count yet. Both the bill's own figure and its books
(home) figure follow the rule. As of today the report matches the stored open amounts.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.payable_tables import supplier_payable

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
            "name": "As Of Payables Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount="100.00", day="2026-03-01", due="2026-03-31"):
    return _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": day, "due_date": due})["data"]["number"]


def _pay(eng, owner, amount, day):
    return _approve(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": amount, "date": day})["data"]["number"]


def _reverse(eng, owner, payment, day):
    return _approve(eng, owner, "reverse_supplier_payment", {
        "payment": payment, "date": day})["data"]["number"]


def _aged(eng, owner, as_of=None):
    fields = {"report": "aged_payables"}
    if as_of is not None:
        fields["as_of"] = as_of
    res = door.act(eng, "get_report", fields, owner)
    assert res["kind"] == "read", res
    return res


def _rows(res):
    return [(r["bill"], r["outstanding"]) for r in res["data"]["rows"]]


def test_payment_after_the_date_leaves_the_bill_open(books):
    eng, owner = books
    number = _bill(eng, owner)
    _pay(eng, owner, "100.00", "2026-04-15")
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == [(number, "100.00")]
    assert then["data"]["total"] == "100.00"
    now = _aged(eng, owner)
    assert (_rows(now), now["data"]["total"]) == ([], "0.00")


def test_payment_on_or_before_the_date_closes_the_bill(books):
    eng, owner = books
    early = _bill(eng, owner)
    _pay(eng, owner, "100.00", "2026-03-20")
    assert _rows(_aged(eng, owner, "2026-03-31")) == []
    assert _aged(eng, owner, "2026-03-31")["data"]["total"] == "0.00"
    assert _aged(eng, owner, "2026-03-19")["data"]["total"] == "100.00"
    late = _bill(eng, owner, day="2026-03-05", due="2026-04-04")
    _pay(eng, owner, "100.00", "2026-03-31")
    assert _rows(_aged(eng, owner, "2026-03-31")) == []
    assert (early, late) != (late, early)


def test_reversal_on_or_before_the_date_leaves_the_bill_open(books):
    eng, owner = books
    number = _bill(eng, owner)
    payment = _pay(eng, owner, "100.00", "2026-03-10")
    _reverse(eng, owner, payment, "2026-03-20")
    assert _rows(_aged(eng, owner, "2026-03-15")) == []
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == [(number, "100.00")]
    assert then["data"]["total"] == "100.00"


def test_reversal_after_the_date_still_closes_the_bill_at_it(books):
    eng, owner = books
    number = _bill(eng, owner)
    payment = _pay(eng, owner, "100.00", "2026-03-10")
    _reverse(eng, owner, payment, "2026-04-10")
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == []
    assert then["data"]["total"] == "0.00"
    now = _aged(eng, owner)
    assert _rows(now) == [(number, "100.00")]


def test_part_payment_leaves_the_rest(books):
    eng, owner = books
    number = _bill(eng, owner)
    _pay(eng, owner, "60.00", "2026-03-15")
    _pay(eng, owner, "40.00", "2026-04-15")
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == [(number, "40.00")]
    assert then["data"]["total"] == "40.00"
    assert _rows(_aged(eng, owner)) == []


def test_foreign_bill_home_amount_follows_the_same_rule(books, monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng, owner = books
    _approve(eng, owner, "set_exchange_rate", {
        "currency": "EUR", "rate": "1.085", "date": "2026-03-01"})
    number = _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": "2026-03-01", "due_date": "2026-03-31", "currency": "EUR"})["data"]["number"]
    before = _aged(eng, owner, "2026-03-11")
    assert [(r["bill"], r["outstanding"], r["transaction_outstanding"]) for r in before["data"]["rows"]] == [
        (number, "868.00", "800.00")]
    _approve(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "300.00", "currency": "EUR",
        "rate": "1.09", "date": "2026-03-12"})
    then = _aged(eng, owner, "2026-03-31")
    assert [(r["bill"], r["outstanding"], r["transaction_outstanding"]) for r in then["data"]["rows"]] == [
        (number, "542.50", "500.00")]
    _approve(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "500.00", "currency": "EUR",
        "rate": "1.09", "date": "2026-04-15"})
    assert [(r["bill"], r["outstanding"], r["transaction_outstanding"])
            for r in _aged(eng, owner, "2026-03-31")["data"]["rows"]] == [(number, "542.50", "500.00")]
    assert _rows(_aged(eng, owner)) == []


def test_as_of_today_matches_the_stored_open_amounts(books):
    eng, owner = books
    first = _bill(eng, owner, amount="100.00", day="2026-03-01", due="2026-03-31")
    second = _bill(eng, owner, amount="250.00", day="2026-03-05", due="2026-04-04")
    third = _bill(eng, owner, amount="80.00", day="2026-03-10", due="2026-04-09")
    _pay(eng, owner, "100.00", "2026-03-20")
    payment = _pay(eng, owner, "250.00", "2026-03-25")
    _reverse(eng, owner, payment, "2026-04-10")
    _pay(eng, owner, "30.00", "2026-04-15")
    now = _aged(eng, owner)
    explicit = _aged(eng, owner, TODAY)
    assert _rows(now) == _rows(explicit)
    assert now["data"]["total"] == explicit["data"]["total"]
    by = {r["bill"]: r for r in now["data"]["rows"]}
    with eng.connect() as conn:
        stored = list(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill")).mappings())
    for row in stored:
        if row["functional_outstanding"] == 0:
            assert row["source_number"] not in by, row["source_number"]
            continue
        listed = by[row["source_number"]]
        assert listed["outstanding"] == format(row["functional_outstanding"], "f"), row["source_number"]
        assert listed.get("transaction_outstanding", listed["outstanding"]) == format(
            row["outstanding"], "f")
    assert set(by) == {second, third}
    assert by[second]["outstanding"] == "220.00"
    assert by[third]["outstanding"] == "80.00"
    assert now["data"]["total"] == "300.00"
    assert first not in by
