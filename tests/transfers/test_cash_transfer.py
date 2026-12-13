"""A transfer takes a bank or a cash leaf, as the US chart seeds them.

Fresh books carry the US chart, where Cash on Hand (1110) is a ``cash``
leaf. On the base code only ``bank`` leaves pass, so a transfer to the
seeded cash is refused ``account_not_bank`` and cash never appears in the
unknown-account choices.
"""
from __future__ import annotations

import sys
from decimal import Decimal

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_usa.seed import apply_usa_chart


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Cash Transfer Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            apply_usa_chart(company_ctx(conn))
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _balance(eng, number: str) -> Decimal:
    with eng.connect() as conn:
        rows = conn.execute(
            select(m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit)
            .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
            .where(m.account.c.number == number)).all()
    return sum((d - c for d, c in rows), Decimal("0"))


def _lines(posted) -> list[tuple[str, str, str]]:
    return [(ln["account"], ln["side"], ln["amount"])
            for posting in posted["ledger"] for ln in posting["lines"]]


def _transfer(eng, owner, fields) -> tuple[dict, dict]:
    card = door.act(eng, "record_transfer", dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def test_bank_to_seeded_cash_gives_a_card(books):
    owner = door.person(books)
    card, posted = _transfer(books, owner, {"source": "1100", "destination": "1110",
                                            "amount": "1000.00", "date": "2026-01-12"})
    assert card["title"] == "Record a transfer"
    assert card["books"] == [
        {"text": "1110 Cash on Hand: debit 1,000.00 USD", "amount": "1000.00"},
        {"text": "1100 Bank: credit 1,000.00 USD", "amount": "1000.00"}]
    assert _lines(posted) == [("1110", "debit", "1000.00"), ("1100", "credit", "1000.00")]
    assert str(_balance(books, "1110")) == "1000.00"
    assert str(_balance(books, "1100")) == "-1000.00"


def test_cash_to_bank_gives_a_card(books):
    owner = door.person(books)
    card, posted = _transfer(books, owner, {"source": "1110", "destination": "1100",
                                            "amount": "50.00", "date": "2026-01-12"})
    assert card["kind"] == "card"
    assert _lines(posted) == [("1100", "debit", "50.00"), ("1110", "credit", "50.00")]
    assert str(_balance(books, "1100")) == "50.00"
    assert str(_balance(books, "1110")) == "-50.00"


def test_unknown_account_lists_cash(books):
    owner = door.person(books)
    refused = door.act(books, "record_transfer",
                       {"source": "Nope", "destination": "1100",
                        "amount": "10.00", "date": "2026-01-12"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown"
    labels = [choice["label"] for choice in refused["choices"]]
    assert "1110 Cash on Hand" in labels, labels
    assert "1100 Bank" in labels, labels


def test_rent_as_destination_still_refused(books):
    owner = door.person(books)
    refused = door.act(books, "record_transfer",
                       {"source": "1100", "destination": "6100",
                        "amount": "10.00", "date": "2026-01-12"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_not_bank"
    assert refused["text"] == "6100 Rent is not a bank or cash account."
