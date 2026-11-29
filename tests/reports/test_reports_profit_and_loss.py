"""Profit and loss for a period."""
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


def _post_journal(engine, posting_date, debit_number, credit_number, amount):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(_acc(ctx, debit_number), debit=Decimal(amount)),
            ledger.Line(_acc(ctx, credit_number), credit=Decimal(amount)),
        ])


def _close_year(engine, label):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id,
            m.fiscal_year.c.label == label)).mappings().one()
        ledger.lock_through(ctx, fy["end_date"])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        fy_id = ctx.conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.company_id == ctx.company_id,
            m.fiscal_year.c.label == label)).scalar_one()
        return ledger.close_year(ctx, fy_id)


def test_1_worked_example(fresh):
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    _post_expense(fresh, date(2026, 3, 12), "5200", "45.00")
    res = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["income_total"] == "270.00"
    assert res["data"]["expense_total"] == "45.00"
    assert res["data"]["profit"] == "225.00"
    assert res["data"]["currency"] == "USD"
    assert res["data"]["from"] == "2026-03-01"
    assert res["data"]["to"] == "2026-03-31"
    assert res["data"]["rows"] == [
        {"number": "4000", "name": "Income", "indent": 0, "parent": None, "amount": "270.00"},
        {"number": "4100", "name": "Sales", "indent": 1, "parent": "4000", "amount": "270.00"},
        {"number": "5000", "name": "Cost of Goods Sold", "indent": 0, "parent": None, "amount": "45.00"},
        {"number": "5200", "name": "Stock Adjustment", "indent": 1, "parent": "5000", "amount": "45.00"},
    ]
    assert res["text"] == (
        "Profit for March 2026 is 225.00: income 270.00, expense 45.00.\n"
        "  4100 Sales  270.00\n"
        "  5200 Stock Adjustment  45.00"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "profit", "225.00"),
        ("total", "income", "270.00"),
        ("total", "expense", "45.00"),
        ("row", "4100 Sales", "270.00"),
        ("row", "5200 Stock Adjustment", "45.00"),
    ]


def test_2_single_invoice_150(fresh):
    _post_invoice(fresh, date(2026, 3, 10), "150.00")
    res = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["income_total"] == "150.00"
    assert res["data"]["profit"] == "150.00"
    assert Decimal(res["data"]["expense_total"]) == 0
    assert res["text"] == (
        "Profit for March 2026 is 150.00: income 150.00, expense 0.00.\n"
        "  4100 Sales  150.00"
    )


def test_3_closing_posting_excluded(fresh):
    _post_invoice(fresh, date(2025, 3, 10), "270.00")
    _post_expense(fresh, date(2025, 3, 12), "5200", "45.00")
    result = _close_year(fresh, 2025)
    assert result is not None
    with fresh.connect() as conn:
        ctx = company_ctx(conn)
        closing = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == ledger.CLOSING)).all()
        assert len(closing) == 1
    full = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2025-01-01", "end": "2025-12-31"},
    }, _owner(fresh))
    assert full["kind"] == "read"
    assert full["data"]["income_total"] == "270.00"
    assert full["data"]["expense_total"] == "45.00"
    assert full["data"]["profit"] == "225.00"
    december = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2025-12-01", "end": "2025-12-31"},
    }, _owner(fresh))
    assert december["kind"] == "read"
    assert december["data"]["rows"] == []
    assert december["text"] == "No entries in that period."
    assert Decimal(december["data"]["income_total"]) == 0
    assert Decimal(december["data"]["expense_total"]) == 0
    assert Decimal(december["data"]["profit"]) == 0


def test_4_group_row_sums_leaves(fresh):
    _post_invoice(fresh, date(2026, 3, 10), "200.00")
    _post_journal(fresh, date(2026, 3, 12), "4120", "1100", "50.00")
    res = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"},
    }, _owner(fresh))
    assert res["kind"] == "read"
    by = {r["number"]: r for r in res["data"]["rows"]}
    assert by["4100"]["amount"] == "200.00"
    assert by["4120"]["amount"] == "-50.00"
    assert by["4120"]["parent"] == "4000"
    leaves = [r for r in res["data"]["rows"] if r["parent"] == "4000"]
    assert {r["number"] for r in leaves} == {"4100", "4120"}
    assert Decimal(by["4000"]["amount"]) == sum((Decimal(r["amount"]) for r in leaves), Decimal("0"))
    assert by["4000"]["amount"] == "150.00"
    assert res["data"]["income_total"] == "150.00"
    assert res["data"]["profit"] == "150.00"


def test_5_empty_period(fresh):
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    res = door.act(fresh, "get_report", {
        "report": "profit_and_loss",
        "period": {"kind": "from_to", "start": "2026-04-01", "end": "2026-04-30"},
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert res["text"] == "No entries in that period."
    assert res["amounts"] == []
    assert Decimal(res["data"]["income_total"]) == 0
    assert Decimal(res["data"]["expense_total"]) == 0
    assert Decimal(res["data"]["profit"]) == 0
