"""Gross profit leaves out the year-end closing posting.

`profit.run` read every posting in the period, the year-end closing posting
included, while `profit_and_loss` leaves it out. After `close_year` the
closing lines reverse the year's income and expense, so the year's profit
went to no data (the year nets to zero) and December or the last quarter
gave a part figure (their own trading less the whole year's reversal).

Made-up books with the test mark, posted through the ledger as setup (the
year-end forms) and read through `door.act` only.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.setup import create_company

COMPANY = "Profit Close Co"

YEAR = {"kind": "year", "year": 2026}
DECEMBER = {"kind": "from_to", "start": "2026-12-01", "end": "2026-12-31"}
Q4 = {"kind": "from_to", "start": "2026-10-01", "end": "2026-12-31"}


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-01-15")
    eng = empty_books()
    try:
        create_company(eng, COMPANY)  # fiscal years 2025-2027, plugins on
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def owner(books):
    return door.person(books)


def _ctx_of(conn, name: str = COMPANY):
    return company_ctx(conn, actor="owner", company_name=name)


def _post(books, posting_date: date, debit: str, credit: str, amount: str):
    """A balanced journal through the ledger, as setup."""
    with books.begin() as conn:
        ctx = _ctx_of(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in {debit, credit}}
        amt = Decimal(amount)
        return ledger.post(ctx, posting_date, "journal", new_id(),
                           [ledger.Line(acc[debit], debit=amt), ledger.Line(acc[credit], credit=amt)])


def _lock(books, through: date) -> int:
    with books.begin() as conn:
        return ledger.lock_through(_ctx_of(conn), through)


def _close_direct(books, label: int):
    """Close a year through the engine, as setup for a later year's gates."""
    with books.begin() as conn:
        ctx = _ctx_of(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one()
        return ledger.close_year(ctx, fy["id"])


def _profit(books, owner, period):
    read = door.act(books, "get_metric", {"metric": "profit", "period": dict(period)}, owner)
    assert read["kind"] == "read", read
    return read


def _close_year(books, owner, year: int):
    card = door.act(books, "close_year", {"year": year}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _trading_2026(books):
    """Sales and cost across the year, with a return and a discount in December."""
    _post(books, date(2026, 3, 10), "1100", "4100", "10000.00")
    _post(books, date(2026, 3, 11), "5100", "1100", "6000.00")
    _post(books, date(2026, 10, 5), "1100", "4100", "5000.00")
    _post(books, date(2026, 10, 6), "5100", "1100", "2000.00")
    _post(books, date(2026, 12, 5), "1100", "4100", "8000.00")
    _post(books, date(2026, 12, 6), "5100", "1100", "3000.00")
    _post(books, date(2026, 12, 10), "4130", "1100", "1000.00")
    _post(books, date(2026, 12, 12), "4120", "1100", "500.00")


def test_closed_year_profit_matches_before_close(books, owner):
    _trading_2026(books)
    before_year = _profit(books, owner, YEAR)
    before_dec = _profit(books, owner, DECEMBER)
    before_q4 = _profit(books, owner, Q4)
    assert before_year["data"]["value"] == "10500.00", before_year
    assert before_year["data"]["rows"] == [{"name": "Sales", "value": "21500.00"},
                                           {"name": "Cost of goods sold", "value": "11000.00"}], before_year
    assert before_dec["data"]["value"] == "3500.00", before_dec
    assert before_dec["data"]["rows"] == [{"name": "Sales", "value": "6500.00"},
                                          {"name": "Cost of goods sold", "value": "3000.00"}], before_dec
    assert before_q4["data"]["value"] == "6500.00", before_q4
    assert before_q4["data"]["rows"] == [{"name": "Sales", "value": "11500.00"},
                                         {"name": "Cost of goods sold", "value": "5000.00"}], before_q4

    _lock(books, date(2025, 12, 31))
    _close_direct(books, 2025)
    _lock(books, date(2026, 12, 31))
    posted = _close_year(books, owner, 2026)
    assert len(posted["ledger"]) == 1
    assert posted["ledger"][0]["voucher_type"] == "year_end_close"

    after_year = _profit(books, owner, YEAR)
    after_dec = _profit(books, owner, DECEMBER)
    after_q4 = _profit(books, owner, Q4)
    assert after_year["data"]["value"] == before_year["data"]["value"], after_year
    assert after_year["data"]["rows"] == before_year["data"]["rows"], after_year
    assert after_dec["data"]["value"] == before_dec["data"]["value"], after_dec
    assert after_dec["data"]["rows"] == before_dec["data"]["rows"], after_dec
    assert after_q4["data"]["value"] == before_q4["data"]["value"], after_q4
    assert after_q4["data"]["rows"] == before_q4["data"]["rows"], after_q4


def test_period_with_only_closing_is_no_data(books, owner):
    _post(books, date(2026, 3, 10), "1100", "4100", "10000.00")
    _post(books, date(2026, 3, 11), "5100", "1100", "6000.00")
    before = _profit(books, owner, DECEMBER)
    assert before["data"]["value"] is None, before

    _lock(books, date(2025, 12, 31))
    _close_direct(books, 2025)
    _lock(books, date(2026, 12, 31))
    posted = _close_year(books, owner, 2026)
    assert len(posted["ledger"]) == 1
    assert posted["ledger"][0]["voucher_type"] == "year_end_close"
    assert posted["ledger"][0]["date"] == "2026-12-31"

    after = _profit(books, owner, DECEMBER)
    assert after["data"]["value"] is None, after
    assert after["data"]["rows"] == [], after
    assert after["amounts"] == [], after
