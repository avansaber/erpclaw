"""Reports frame: get_report with account_balances."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.masters import create_party


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _acc(ctx, number):
    return ledger.account_by_number(ctx, number)["id"]


def _customer(ctx, name="Test Customer"):
    return create_party(ctx, "customer", name)


def _post_bank_opened(engine, posting_date=date(2026, 1, 5), amount="5000.00"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal(amount)),
            ledger.Line(_acc(ctx, "3900"), credit=Decimal(amount)),
        ])


def _post_invoice(engine, posting_date, amount, customer_name="Test Customer"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == customer_name)).scalar_one_or_none()
        if pid is None:
            pid = _customer(ctx, customer_name)
        ledger.post(ctx, posting_date, "sales_invoice", new_id(), [
            ledger.Line(_acc(ctx, "1200"), debit=Decimal(amount), party_id=pid),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal(amount)),
        ])


def _post_expense(engine, posting_date, account_number, amount):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(_acc(ctx, account_number), debit=Decimal(amount)),
            ledger.Line(_acc(ctx, "1100"), credit=Decimal(amount)),
        ])


def test_1_unknown_report_lists_names(fresh):
    res = door.act(fresh, "get_report", {"report": "nope"}, _owner(fresh))
    assert res["kind"] == "refusal"
    assert res["code"] == "report_unknown"
    assert "account_balances" in res["text"]


def test_2_bad_period_refuses_invalid_period(fresh):
    res = door.act(fresh, "get_report", {
        "report": "account_balances",
        "period": {"kind": "from_to", "start": "2026-03-31", "end": "2026-03-01"},
    }, _owner(fresh))
    assert res["kind"] == "refusal"
    assert res["code"] == "invalid_period"


def test_3_worked_example(fresh):
    _post_bank_opened(fresh)
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["debit_total"] == "5270.00"
    assert res["data"]["credit_total"] == "5270.00"
    assert res["data"]["as_of"] == "2026-03-31"
    rows = res["data"]["rows"]
    assert [(r["number"], r["balance"], r["side"]) for r in rows] == [
        ("1100", "5000.00", "Dr"),
        ("1200", "270.00", "Dr"),
        ("3900", "5000.00", "Cr"),
        ("4100", "270.00", "Cr"),
    ]
    assert [r["indent"] for r in rows] == [1, 1, 1, 1]
    assert res["text"] == (
        "Account balances as of 31 Mar 2026: total debits 5,270.00, total credits 5,270.00.\n"
        "  1100 Bank  5,000.00 Dr\n"
        "  1200 Accounts Receivable  270.00 Dr\n"
        "  3900 Opening Balance Equity  5,000.00 Cr\n"
        "  4100 Sales  270.00 Cr"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "debits", "5270.00"),
        ("total", "credits", "5270.00"),
        ("row", "1100 Bank", "5000.00"),
        ("row", "1200 Accounts Receivable", "270.00"),
        ("row", "3900 Opening Balance Equity", "5000.00"),
        ("row", "4100 Sales", "270.00"),
    ]


def test_4_last_fy_income_absent_this_fy_shows(fresh):
    _post_invoice(fresh, date(2025, 12, 10), "100.00")
    _post_invoice(fresh, date(2026, 3, 10), "30.00")
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    by = {r["number"]: r for r in res["data"]["rows"]}
    assert by["4100"]["balance"] == "30.00"
    assert by["1200"]["balance"] == "130.00"


def test_5_root_type_income_only(fresh):
    _post_bank_opened(fresh)
    _post_invoice(fresh, date(2026, 3, 10), "100.00")
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "as_of": "2026-03-31", "root_type": "Income",
    }, _owner(fresh))
    assert res["kind"] == "read"
    rows = res["data"]["rows"]
    assert rows, "expected income rows"
    assert all(r["number"].startswith("4") for r in rows)
    assert {r["number"] for r in rows} == {"4100"}
    assert rows[0]["balance"] == "100.00"


def test_6_unknown_account_has_choices(fresh):
    _post_bank_opened(fresh)
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "account": "Nope Account Xyz",
    }, _owner(fresh))
    assert res["kind"] == "refusal"
    assert res["code"] == "account_unknown"
    assert res["choices"], "expected choices for unknown account"


def test_7_future_as_of_caps_at_today(fresh):
    _post_bank_opened(fresh)
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    today = door.books(fresh)["today"]
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "as_of": "2027-01-01",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["as_of"] == today
    assert "today" in res["text"].lower()
    assert "2027" in res["text"] or "asked" in res["text"].lower()
    assert len(res["data"]["rows"]) == 4


def test_8_empty_books_answer_no_entries(fresh):
    res = door.act(fresh, "get_report", {
        "report": "account_balances", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert "No entries in that period." in res["text"]


def test_9_more_than_8_rows_tails_text(fresh):
    _post_bank_opened(fresh, amount="10000.00")
    expenses = ["6100", "6200", "6210", "6300", "6830", "6900", "5200", "5210", "5100"]
    for i, number in enumerate(expenses):
        _post_expense(fresh, date(2026, 3, 5 + i), number, "100.00")
    res = door.act(fresh, "get_report", {"report": "account_balances"}, _owner(fresh))
    assert res["kind"] == "read"
    rows = res["data"]["rows"]
    assert len(rows) > 8
    assert f"plus {len(rows) - 8} more rows." in res["text"]
    text_rows = [ln for ln in res["text"].split("\n") if ln.startswith("  ")]
    assert len(text_rows) == 8
