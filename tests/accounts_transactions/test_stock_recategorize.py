"""A recategorize never posts to a stock account.

recategorize_transaction could move a line onto
1300 Inventory, or move a stock line off it, with a journal. Either way 1300
moves away from the stock ledger and the year-end stock gate then fails.
ERPNext refuses a journal line on a stock account ("can only be updated via
Stock Transactions"); a recategorize posts a journal, so both its lines
keep the same rule.

Fix: recategorize refuses when the source line or the new account is of
type stock, with stock_account and the stock actions that may change it.
Control lines still refuse control_account first and document-owned lines
still refuse document_has_undo.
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


STOCK_TEXT = ("1300 Inventory can only be changed by stock actions: "
              "goods received, opening stock, a stock count.")


def test_recategorize_onto_stock_refuses(books):
    post(books, "2026-01-09", "journal", "JE-2026-00004",
         [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    before = last_seq(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "1300"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "stock_account", out
    assert out["text"] == STOCK_TEXT, out
    assert last_seq(books) == before


def test_recategorize_from_stock_refuses(books):
    post(books, "2026-01-09", "journal", "JE-2026-00005",
         [("1300", "100.00", "0.00", None), ("1100", "0.00", "100.00", None)])
    before = last_seq(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00005", "line": 1, "account": "6020"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "stock_account", out
    assert out["text"] == STOCK_TEXT, out
    assert last_seq(books) == before


def test_recategorize_between_plain_accounts_still_cards(books):
    post(books, "2026-01-09", "journal", "JE-2026-00004",
         [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 1, "account": "6030"},
                    door.person(books))
    assert card["kind"] == "card", card
