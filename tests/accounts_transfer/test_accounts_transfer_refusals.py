"""record_transfer refusals, in check order, changing nothing."""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Transfer Co")
        db.mark_demo(eng, db.EVAL_MARK)
        _add_cash(eng)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _add_cash(eng) -> None:
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        parent = ledger.account_by_number(ctx, "1000")
        conn.execute(m.account.insert().values(
            id=new_id(), company_id=ctx.company_id, number="1110", name="Cash on Hand",
            root_type="asset", account_type="bank", is_group=False,
            parent_id=parent["id"], frozen=False, normal_side="debit"))


def _refuse(eng, owner, fields) -> dict:
    before = snapshot(eng)
    refused = door.act(eng, "record_transfer", dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    assert changes(before, snapshot(eng)) == {}
    return refused


@pytest.mark.parametrize("said, text", [
    ("4100", "4100 Sales is not a bank or cash account."),
    ("1000", "1000 Assets is not a bank or cash account."),
])
def test_non_bank_destination_refused(books, said, text):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": said,
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "account_not_bank"
    assert refused["text"] == text


def test_frozen_bank_account_refused(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(m.account.update().where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1110")
            .values(frozen=True))
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": "1110",
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "account_not_bank"
    assert refused["text"] == "1110 Cash on Hand is not a bank or cash account."


@pytest.mark.parametrize("source, destination", [("1100", "1100"), ("1100", "Bank")])
def test_same_account_twice_refused(books, source, destination):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": source, "destination": destination,
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "same_account"
    assert refused["text"] == "The money already sits there; name two accounts."


def test_unknown_source_refused_with_bank_choices(books):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "Nope", "destination": "1110",
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "account_unknown"
    assert refused["choices"] == [
        {"label": "1100 Bank", "fields": {"source": "1100 Bank"}},
        {"label": "1110 Cash on Hand", "fields": {"source": "1110 Cash on Hand"}}]


def test_unknown_destination_refused_with_bank_choices(books):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": "Nope",
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "account_unknown"
    assert refused["choices"] == [
        {"label": "1100 Bank", "fields": {"destination": "1100 Bank"}},
        {"label": "1110 Cash on Hand", "fields": {"destination": "1110 Cash on Hand"}}]


@pytest.mark.parametrize("amount", ["0", "-5", "0.00", "abc", "1.234"])
def test_bad_amounts_refused(books, amount):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": "1110",
                                     "amount": amount, "date": "2026-01-12"})
    assert refused["code"] == "bad_amount"


def test_float_amount_refused_by_the_door(books):
    owner = door.person(books)
    refused = door.act(books, "record_transfer",
                       {"source": "1100", "destination": "1110", "amount": 100.0,
                        "date": "2026-01-12"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "not_exact")


def test_future_date_refused(books):
    owner = door.person(books)
    tomorrow = date.fromisoformat(os.environ["ERPCLAW_TODAY"]) + timedelta(days=1)
    refused = _refuse(books, owner, {"source": "1100", "destination": "1110",
                                     "amount": "10.00", "date": tomorrow.isoformat()})
    assert refused["code"] == "future_date"
    assert refused["text"] == "A transfer can't be dated in the future."


def test_locked_period_refused(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        period = ledger.find_period(ctx, date(2026, 1, 12))
        ledger.set_period_status(ctx, period["id"], "locked")
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": "1110",
                                     "amount": "10.00", "date": "2026-01-12"})
    assert refused["code"] == "period_closed"


def test_date_outside_every_year_refused(books):
    owner = door.person(books)
    refused = _refuse(books, owner, {"source": "1100", "destination": "1110",
                                     "amount": "10.00", "date": "2020-06-15"})
    assert refused["code"] == "no_period"
