"""A line that was already moved cannot be recategorized again.

recategorize_transaction reads the original line and
posts "credit the source, debit the new account" without looking for an
earlier recategorize of that line. A second card moves the amount off the
source account a second time.

Example: posting 12, line 1: 45.00 debit on 6020 Travel. First recategorize
to 6030 posts JE-1 (6020 credit, 6030 debit). A second recategorize of the
same voucher line to 6040 must refuse naming JE-1; the owner recategorizes
that journal's line instead. On main the second card posts JE-2 (6020
credit, 6040 debit), leaving 6020 at -45.00.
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
            masters.create_party(ctx, "customer", "Hooli")
            masters.create_party(ctx, "supplier", "Copperline Metals")
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, day, voucher_type, voucher_id, spec):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit, who in spec:
            acc = ledger.account_by_number(ctx, number)
            party_id = None
            if who is not None:
                kind = "customer" if acc["account_type"] == "receivable" else "supplier"
                party_id = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == kind,
                    m.party.c.name == who)).scalar_one()
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit),
                                     party_id=party_id))
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id, lines).seq


def last_seq(eng):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.posting_chain_head.c.last_seq).where(
            m.posting_chain_head.c.company_id == ctx.company_id)).scalar_one()


def balance(eng, number, day):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"],
                              date.fromisoformat(day))


def travel_posting(eng):
    return post(eng, "2026-01-09", "journal", "JE-2026-00004",
                [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])


def test_second_recategorize_of_same_line_refuses_naming_first_journal(books):
    travel_posting(books)
    owner = door.person(books)
    first = door.act(books, "recategorize_transaction",
                     {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert first["kind"] == "card", first
    posted = door.approve(books, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    journal = posted["data"]["number"]
    before = last_seq(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6040"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "already_recategorized", out
    assert journal in out["text"], out
    assert last_seq(books) == before
    assert balance(books, "6020", "2026-01-31") == Decimal("0")
    assert balance(books, "6030", "2026-01-31") == Decimal("45.00")
    assert balance(books, "6040", "2026-01-31") == Decimal("0")


def test_second_recategorize_by_posting_number_also_refuses(books):
    seq = travel_posting(books)
    owner = door.person(books)
    first = door.act(books, "recategorize_transaction",
                     {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert first["kind"] == "card", first
    posted = door.approve(books, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    journal = posted["data"]["number"]
    out = door.act(books, "recategorize_transaction",
                   {"voucher": str(seq), "line": 1, "account": "6040"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "already_recategorized", out
    assert journal in out["text"], out


def test_recategorizing_the_first_journal_line_moves_from_where_it_is(books):
    travel_posting(books)
    owner = door.person(books)
    first = door.act(books, "recategorize_transaction",
                     {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert first["kind"] == "card", first
    posted = door.approve(books, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    journal = posted["data"]["number"]
    card = door.act(books, "recategorize_transaction",
                    {"voucher": journal, "line": 2, "account": "6040"}, owner)
    assert card["kind"] == "card", card
    moved = door.approve(books, card["card_id"], card["digest"], owner)
    assert moved["kind"] == "posted", moved
    assert balance(books, "6020", "2026-01-31") == Decimal("0")
    assert balance(books, "6030", "2026-01-31") == Decimal("0")
    assert balance(books, "6040", "2026-01-31") == Decimal("45.00")


def test_other_line_of_same_posting_stays_movable(books):
    travel_posting(books)
    owner = door.person(books)
    first = door.act(books, "recategorize_transaction",
                     {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert first["kind"] == "card", first
    assert door.approve(books, first["card_id"], first["digest"], owner)["kind"] == "posted"
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 2, "account": "6030"}, owner)
    assert card["kind"] == "card", card
