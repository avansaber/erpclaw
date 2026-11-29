"""What a manual journal entry refuses, through the door."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select, update

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Journal Refusal Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _refuse(books, fields):
    eng, owner = books
    out = door.act(eng, "record_journal", fields, owner)
    assert out["kind"] == "refusal", out
    return out


def test_unbalanced_lines_refuse(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "99.99"}]})
    assert out["code"] == "unbalanced"


def test_line_with_both_sides_refuses(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": "100.00"},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "one_side_per_line"


def test_line_with_neither_side_refuses(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": None, "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "one_side_per_line"


def test_single_line_refuses(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None}]})
    assert out["code"] == "too_few_lines"


def test_group_account_refuses(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6000", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "group_account"


def test_frozen_account_refuses(books):
    eng, _ = books
    with eng.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == "6100").values(frozen=True))
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "frozen_account"


def test_unknown_account_refuses_with_line_field(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "No Such Account", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "account_unknown"
    assert out["field"] == "lines.0.account"


def test_receivable_line_refuses_without_party(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "1200", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "receivable_needs_party"


def test_payable_line_refuses_without_party(books):
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "2100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "payable_needs_party"


def test_locked_period_refuses(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        pid = conn.execute(select(m.fiscal_period.c.id).where(
            m.fiscal_period.c.company_id == ctx.company_id,
            m.fiscal_period.c.start_date == date(2026, 1, 1))).scalar_one()
        ledger.set_period_status(ctx, pid, "locked")
    out = _refuse(books, {"date": "2026-01-31", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "period_closed"


def test_future_date_refuses(books):
    eng, owner = books
    today = date.fromisoformat(door.books(eng)["today"])
    out = _refuse(books, {"date": (today + date.resolution).isoformat(), "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "future_date"
    assert out["text"] == "A journal entry can't be dated in the future."


def test_date_outside_every_fiscal_year_refuses(books):
    out = _refuse(books, {"date": "2031-06-15", "lines": [
        {"account": "6100", "debit": "100.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "100.00"}]})
    assert out["code"] == "no_period"
