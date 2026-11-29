"""already_recategorized matches a link, not a memo text.

On main, plan_recategorize queries posting.memo == "reclassifies posting {seq} line {no}",
and record_journal's memo is free text, so a manual journal with that memo blocks
the line by mistake. After the fix, a manual journal with that memo does not block,
while a real reclassification still does.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger
from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            accounts.create_account(ctx, number="6020", name="Travel", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="6030", name="Office Supplies", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="6040", name="Postage", root="expense",
                                    parent="6000", account_type=None)
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, day, voucher_type, voucher_id, spec):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit in spec:
            acc = ledger.account_by_number(ctx, number)
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit)))
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id, lines).seq


def travel_posting(eng):
    return post(eng, "2026-01-09", "journal", "JE-2026-00004",
                [("6020", "45.00", "0.00"), ("1100", "0.00", "45.00")])


def test_manual_journal_with_reclassification_memo_does_not_block(books):
    seq = travel_posting(books)
    owner = door.person(books)
    memo = f"reclassifies posting {seq} line 1"
    card = door.act(books, "record_journal",
                    {"memo": memo,
                     "lines": [{"account": "6030", "debit": "10.00"},
                               {"account": "1100", "credit": "10.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert out["kind"] == "card", out


def test_real_reclassification_still_blocks(books):
    travel_posting(books)
    owner = door.person(books)
    first = door.act(books, "recategorize_transaction",
                     {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert first["kind"] == "card", first
    posted = door.approve(books, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    journal = posted["data"]["number"]
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6040"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "already_recategorized", out
    assert journal in out["text"], out
