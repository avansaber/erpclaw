"""The list of account balances takes the sign from the account's own normal side.

Wear on an asset (credit side), dividends on equity (debit side) and sales returns on income (debit side)
each show as a positive balance on their own side, so the two totals agree. After a year that is not closed,
the first days of the next year show the two totals apart, and one line names the year and the difference."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import create_account
from erpclaw_core.common import company_ctx, new_id


@pytest.fixture
def books():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")  # fiscal years 2025-2027, January start
    mark_demo(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        create_account(ctx, number="1490", name="Wear", root="asset", parent="1000", account_type=None,
                       normal_side="credit")
        create_account(ctx, number="3210", name="Dividends", root="equity", parent="3000", account_type=None,
                       normal_side="debit")
    yield eng
    drop_everything(eng)
    eng.dispose()


def _post(engine, posting_date, debit_number, credit_number, amount):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ids = {n: ledger.account_by_number(ctx, n)["id"] for n in (debit_number, credit_number)}
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(ids[debit_number], debit=Decimal(amount)),
            ledger.Line(ids[credit_number], credit=Decimal(amount)),
        ])


def _close(engine, label):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one()
        ledger.lock_through(ctx, fy["end_date"])
        ledger.close_year(ctx, fy["id"])


def _balances(engine, as_of, **more):
    res = door.act(engine, "get_report", {"report": "account_balances", "as_of": as_of, **more},
                   door.person(engine))
    assert res["kind"] == "read", res
    return res


def test_wear_dividends_and_returns_show_on_their_own_side(books):
    _post(books, date(2026, 1, 5), "1100", "3900", "5000.00")
    _post(books, date(2026, 2, 1), "6100", "1490", "100.00")      # wear
    _post(books, date(2026, 2, 2), "3210", "1100", "40.00")       # dividends
    _post(books, date(2026, 2, 3), "1100", "4100", "300.00")
    _post(books, date(2026, 2, 4), "4130", "1100", "25.00")       # sales returns
    res = _balances(books, "2026-02-28")
    rows = {r["number"]: (r["balance"], r["side"]) for r in res["data"]["rows"]}
    assert rows["1490"] == ("100.00", "Cr")
    assert rows["3210"] == ("40.00", "Dr")
    assert rows["4130"] == ("25.00", "Dr")
    assert rows["1100"] == ("5235.00", "Dr")
    assert res["data"]["debit_total"] == res["data"]["credit_total"] == "5400.00"
    assert Decimal(res["data"]["unclosed_profit"]) == 0
    assert "  1490 Wear  100.00 Cr" in res["text"]
    assert "not closed" not in res["text"]
    # the same on a single account
    one = _balances(books, "2026-02-28", account="1490")
    assert [(r["balance"], r["side"]) for r in one["data"]["rows"]] == [("100.00", "Cr")]


def test_overdrawn_bank_stays_negative_on_its_side(books):
    _post(books, date(2026, 1, 5), "6100", "1100", "50.00")
    res = _balances(books, "2026-01-31")
    rows = {r["number"]: (r["balance"], r["side"]) for r in res["data"]["rows"]}
    assert rows["1100"] == ("-50.00", "Dr")


def test_first_days_after_an_open_year_name_the_difference(books):
    _post(books, date(2025, 6, 10), "1100", "4100", "100.00")     # last year's sale, the year never closed
    res = _balances(books, "2026-01-02")
    assert res["data"]["debit_total"] == "100.00"
    assert Decimal(res["data"]["credit_total"]) == 0
    assert res["data"]["unclosed_profit"] == "100.00"
    lines = res["text"].split("\n")
    assert lines[0] == "Account balances as of 02 Jan 2026: total debits 100.00, total credits 0.00."
    assert lines[1] == ("Fiscal year 2025 is not closed: its profit of 100.00 is not in the income and expense "
                        "balances, which is why total debits exceed total credits.")
    assert "100.00" in [a["value"] for a in res["amounts"] if a["of"] == "unclosed profit"]
    # a sale on the first day of the year does not change the difference
    _post(books, date(2026, 1, 1), "1100", "4100", "30.00")
    res = _balances(books, "2026-01-02")
    assert res["data"]["unclosed_profit"] == "100.00"
    assert Decimal(res["data"]["debit_total"]) - Decimal(res["data"]["credit_total"]) == Decimal("100.00")
    # a loss in the open year says so the other way round
    _post(books, date(2025, 7, 1), "6100", "1100", "250.00")
    res = _balances(books, "2026-01-02")
    assert res["data"]["unclosed_profit"] == "-150.00"
    assert ("Fiscal year 2025 is not closed: its loss of 150.00 is not in the income and expense balances, "
            "which is why total credits exceed total debits.") in res["text"].split("\n")
    # the same books a year on, with the open year, keep the line; the list for one root does not claim it
    assert "not closed" not in _balances(books, "2026-01-02", root_type="asset")["text"]


def test_a_closed_year_leaves_the_totals_equal_and_no_line(books):
    _post(books, date(2025, 6, 10), "1100", "4100", "100.00")
    _close(books, 2025)
    res = _balances(books, "2026-01-02")
    assert Decimal(res["data"]["debit_total"]) == Decimal(res["data"]["credit_total"])
    assert "not closed" not in res["text"]
    assert Decimal(res["data"]["unclosed_profit"]) == 0
