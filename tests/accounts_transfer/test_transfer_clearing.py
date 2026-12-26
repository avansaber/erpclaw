"""record_transfer takes a clearing account when the owner names it; it is never one of the choices.

Through door.act and door.approve on made-up books with the test mark.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Books in USD with 1175 Card Settlement, an account of the clearing kind."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_account", {"name": "Card Settlement", "parent": "1000", "number": "1175"})
        _play(eng, owner, "change_account", {"account": "1175", "role": "provider_clearing"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _lines(eng) -> list[tuple[str, str, str]]:
    with eng.connect() as conn:
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.functional_debit,
                                   m.ledger_entry.c.functional_credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
            m.posting.c.voucher_type == "transfer")).all()
    return sorted((n, str(d), str(c)) for n, d, c in rows)


@pytest.mark.parametrize("source, destination", [("1175", "1100"), ("1100", "Card Settlement")])
def test_a_named_clearing_account_takes_a_transfer(books, source, destination):
    eng, owner = books
    _play(eng, owner, "record_transfer",
          {"source": source, "destination": destination, "amount": "315.00", "date": "2026-11-10"})
    debit, credit = ("1100", "1175") if source == "1175" else ("1175", "1100")
    assert _lines(eng) == sorted([(debit, "315.00", "0.00"), (credit, "0.00", "315.00")])


def test_a_clearing_account_is_never_a_choice(books):
    eng, owner = books
    refused = door.act(eng, "record_transfer",
                       {"source": "1100", "destination": "Nowhere", "amount": "315.00"}, owner)
    assert refused["code"] == "account_unknown", refused
    assert refused["choices"] and all("1175" not in choice["label"] for choice in refused["choices"])
