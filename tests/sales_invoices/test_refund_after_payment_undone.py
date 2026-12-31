"""A refund whose payment was undone since is money that the customer owes.

The next money from the customer that no invoice takes covers it first, and the answer of the payment says so.
"Customer credits" and the limit of a new refund count it, so the same money cannot go back twice.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-10-01"
CUSTOMER = "Brightfield Ltd"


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
            "name": "Owed Back Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _owes(eng) -> str:
    """What the customer owes in the ledger: the receivable lines of the customer, debit less credit."""
    le, a, p = m.ledger_entry, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).join(p, p.c.id == le.c.party_id).where(
            a.c.account_type == "receivable", p.c.name == CUSTOMER)).all()
    return format(sum((Decimal(str(d)) - Decimal(str(c)) for d, c in rows), Decimal("0.00")), "f")


def _credits(eng, owner):
    read = door.act(eng, "get_report", {"report": "customer_credits"}, owner)
    assert read["kind"] == "read", read
    return read["data"]


def _pay(eng, owner, amount):
    return _approve(eng, owner, "record_payment", {"customer": CUSTOMER, "amount": amount})


def _refund(eng, owner, amount):
    return door.act(eng, "refund_customer", {"customer": CUSTOMER, "amount": amount}, owner)


def _check_bounces(eng, owner):
    """200.00 on account, 20.00 refunded, then the payment is undone."""
    first = _pay(eng, owner, "200.00")["data"]["number"]
    card = _refund(eng, owner, "20.00")
    assert card["kind"] == "card", card
    refund = door.approve(eng, card["card_id"], card["digest"], owner)["data"]["number"]
    assert _owes(eng) == "-180.00"
    _approve(eng, owner, "reverse_payment", {"payment": first})
    assert _owes(eng) == "20.00"
    return first, refund


def test_money_paid_back_covers_the_refund_and_a_second_refund_is_refused(books):
    eng, owner = books
    first, refund = _check_bounces(eng, owner)

    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "20.00"}, owner)
    assert card["kind"] == "card", card
    owed = f"what {CUSTOMER} owes for refund {refund}, whose payment {first} was undone"
    assert owed in json.dumps(card)
    paid = door.approve(eng, card["card_id"], card["digest"], owner)
    assert paid["kind"] == "posted", paid
    assert f"20.00 USD of it covers {owed}." in paid["text"]
    assert "stays as credit" not in paid["text"]
    assert _owes(eng) == "0.00"
    assert _credits(eng, owner)["rows"] == []
    assert _credits(eng, owner)["total"] == "0"

    again = _refund(eng, owner, "20.00")
    assert again["kind"] == "refusal", again
    assert again["code"] == "refund_exceeds_credit"
    assert "the refundable credit 0.00 USD" in again["text"]
    assert f"20.00 USD of the credit covers {owed}." in again["text"]
    assert _owes(eng) == "0.00"


def test_money_beyond_what_is_owed_stays_as_credit(books):
    eng, owner = books
    first, refund = _check_bounces(eng, owner)
    paid = _pay(eng, owner, "50.00")
    second = paid["data"]["number"]
    assert (f"20.00 USD of it covers what {CUSTOMER} owes for refund {refund}, whose payment {first} was undone. "
            f"30.00 USD stays as credit in {CUSTOMER}'s favour.") in paid["text"]
    assert _owes(eng) == "-30.00"
    data = _credits(eng, owner)
    assert [(r["payment"], r["credit"]) for r in data["rows"]] == [(second, "30.00")]
    assert data["total"] == "30.00"

    too_much = _refund(eng, owner, "30.01")
    assert too_much["kind"] == "refusal", too_much
    assert too_much["code"] == "refund_exceeds_credit"
    card = _refund(eng, owner, "30.00")
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _owes(eng) == "0.00"
    assert _credits(eng, owner)["rows"] == []


def test_the_refund_undone_then_made_again(books):
    eng, owner = books
    _first, refund = _check_bounces(eng, owner)
    _pay(eng, owner, "20.00")
    assert _owes(eng) == "0.00"
    assert _credits(eng, owner)["rows"] == []

    _approve(eng, owner, "reverse_refund", {"refund": refund})
    assert _owes(eng) == "-20.00"
    assert _credits(eng, owner)["total"] == "20.00"

    card = _refund(eng, owner, "20.00")
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _owes(eng) == "0.00"
    assert _credits(eng, owner)["rows"] == []
    again = _refund(eng, owner, "20.00")
    assert again["kind"] == "refusal", again
    assert again["code"] == "refund_exceeds_credit"
