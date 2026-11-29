"""The trial balance on balanced books with an earlier year not closed.

Income and expense open at this fiscal year's start (the year cut); balance-sheet accounts open
with everything before the period. When an earlier year is not closed, its profit or loss stays out of the
income and expense openings while its other side stays in the balance-sheet openings, so closing debits and
closing credits differ by exactly that profit or loss. ERPNext shows its trial balance then
(`trial_balance.py:446-474`); so does this one, with one line that names the year not closed. A difference
the unclosed year does not explain still refuses `trial_balance_off`.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id

JANUARY = {"kind": "from_to", "start": "2026-01-01", "end": "2026-01-31"}
JANUARY_2027 = {"kind": "from_to", "start": "2027-01-01", "end": "2027-01-31"}


def _fresh():
    from conftest import empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")  # fiscal years 2025-2027, January start
    mark_demo(eng)
    return eng


def _drop(eng):
    from conftest import drop_everything

    drop_everything(eng)
    eng.dispose()


def _post(engine, posting_date, debit_number, credit_number, amount):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in (debit_number, credit_number)}
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(acc[debit_number], debit=Decimal(amount)),
            ledger.Line(acc[credit_number], credit=Decimal(amount)),
        ])


def _close(engine, label):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one()
        ledger.lock_through(ctx, fy["end_date"])
        ledger.close_year(ctx, fy["id"])


def _report(engine, period):
    return door.act(engine, "get_report", {"report": "trial_balance", "period": period}, door.person(engine))


def test_unclosed_year_with_a_profit_gives_the_trial_balance():
    eng = _fresh()
    try:
        _post(eng, date(2025, 6, 10), "1100", "4100", "100.00")  # FY2025 sale, the year never closed
        _post(eng, date(2026, 1, 10), "1100", "4100", "30.00")
        res = _report(eng, JANUARY)
        assert res["kind"] == "read", res
        lines = res["text"].split("\n")
        assert lines[:2] == [
            "Trial balance for January 2026: closing debits 130.00, closing credits 30.00.",
            "Fiscal year 2025 is not closed: its profit of 100.00 is not in the income and expense openings, "
            "which is why closing debits exceed closing credits."]
        assert res["data"]["balanced"] is False
        by = {r["number"]: r for r in res["data"]["rows"]}
        assert (by["1100"]["opening_debit"], by["1100"]["debit"], by["1100"]["closing_debit"]) == (
            "100.00", "30.00", "130.00")
        assert (by["4100"]["opening_credit"], by["4100"]["credit"], by["4100"]["closing_credit"]) == (
            "0.00", "30.00", "30.00")  # the year cut stays
        shown = [(a["what"], a["of"], a["value"]) for a in res["amounts"]]
        assert shown[:3] == [("total", "closing debits", "130.00"), ("total", "closing credits", "30.00"),
                             ("total", "unclosed profit", "100.00")]
    finally:
        _drop(eng)


def test_unclosed_year_with_a_loss_gives_the_trial_balance():
    eng = _fresh()
    try:
        _post(eng, date(2025, 6, 10), "6100", "1100", "40.00")  # FY2025 expense, the year never closed
        _post(eng, date(2026, 1, 10), "1100", "4100", "30.00")
        res = _report(eng, JANUARY)
        assert res["kind"] == "read", res
        assert res["text"].split("\n")[:2] == [
            "Trial balance for January 2026: closing debits 30.00, closing credits 70.00.",
            "Fiscal year 2025 is not closed: its loss of 40.00 is not in the income and expense openings, "
            "which is why closing credits exceed closing debits."]
        assert res["data"]["balanced"] is False
    finally:
        _drop(eng)


def test_two_years_not_closed_are_both_named():
    eng = _fresh()
    try:
        _post(eng, date(2025, 6, 10), "1100", "4100", "100.00")
        _post(eng, date(2026, 6, 10), "1100", "4100", "20.00")
        res = _report(eng, JANUARY_2027)
        assert res["kind"] == "read", res
        assert res["text"].split("\n")[:2] == [
            "Trial balance for January 2027: closing debits 120.00, closing credits 0.00.",
            "Fiscal years 2025 and 2026 are not closed: their profit of 120.00 is not in the income and expense "
            "openings, which is why closing debits exceed closing credits."]
    finally:
        _drop(eng)


def test_closed_year_balances_without_the_line():
    eng = _fresh()
    try:
        _post(eng, date(2025, 6, 10), "1100", "4100", "100.00")
        _close(eng, 2025)
        _post(eng, date(2026, 1, 10), "1100", "4100", "30.00")
        res = _report(eng, JANUARY)
        assert res["kind"] == "read", res
        assert res["text"].split("\n")[0] == "Trial balance for January 2026 balances at 130.00."
        assert "not closed" not in res["text"]
        assert res["data"]["balanced"] is True
    finally:
        _drop(eng)


def test_a_difference_the_unclosed_year_does_not_explain_still_refuses():
    eng = _fresh()
    try:
        _post(eng, date(2026, 1, 10), "1100", "4100", "30.00")
        with eng.begin() as conn:  # a stray line no posting balances: books that do not balance
            ctx = company_ctx(conn)
            entry = dict(conn.execute(select(m.ledger_entry).where(
                m.ledger_entry.c.company_id == ctx.company_id)).mappings().first())
            entry.update(id=new_id(), line_no=entry["line_no"] + 10)
            conn.execute(m.ledger_entry.insert().values(**entry))
        res = _report(eng, JANUARY)
        assert (res["kind"], res["code"]) == ("refusal", "trial_balance_off"), res
    finally:
        _drop(eng)
