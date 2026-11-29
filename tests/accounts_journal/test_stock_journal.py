"""A journal never posts to a stock account.

record_journal could post to 1300 Inventory
directly, moving it away from the stock ledger. After such a line the stock
on hand and 1300 differ and no stock action can bring them together; the
year-end stock gate then fails. ERPNext refuses a journal line on a stock
account ("can only be updated via Stock Transactions").

Fix: record_journal refuses any line on an account of type stock with
stock_account, naming the stock actions that may change it.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Journal Stock Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _last_seq(eng):
    with eng.connect() as conn:
        from erpclaw_core.common import company_ctx
        ctx = company_ctx(conn)
        return conn.execute(select(m.posting_chain_head.c.last_seq).where(
            m.posting_chain_head.c.company_id == ctx.company_id)).scalar_one()


STOCK_TEXT = ("1300 Inventory can only be changed by stock actions: "
              "goods received, opening stock, a stock count.")


def test_journal_debit_to_stock_refuses(books):
    eng, owner = books
    before = _last_seq(eng)
    out = door.act(eng, "record_journal", {"date": "2026-01-31", "lines": [
        {"account": "1300", "debit": "500.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "500.00"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "stock_account", out
    assert out["text"] == STOCK_TEXT, out
    assert _last_seq(eng) == before


def test_journal_credit_to_stock_refuses(books):
    eng, owner = books
    before = _last_seq(eng)
    out = door.act(eng, "record_journal", {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "500.00", "credit": None},
        {"account": "1300", "debit": None, "credit": "500.00"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "stock_account", out
    assert out["text"] == STOCK_TEXT, out
    assert _last_seq(eng) == before


def test_journal_without_stock_still_cards(books):
    eng, owner = books
    card = door.act(eng, "record_journal", {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]}, owner)
    assert card["kind"] == "card", card
