"""Balance sheet as of a date."""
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


def _supplier(ctx, name="Test Supplier"):
    return create_party(ctx, "supplier", name)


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


def _post_income_with_vat(engine, posting_date, bank_amount, revenue_amount, vat_amount,
                          supplier_name="Test Supplier"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        sid = ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "supplier",
            m.party.c.name == supplier_name)).scalar_one_or_none()
        if sid is None:
            sid = _supplier(ctx, supplier_name)
        ledger.post(ctx, posting_date, "supplier_payment", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal(bank_amount)),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal(revenue_amount)),
            ledger.Line(_acc(ctx, "2100"), credit=Decimal(vat_amount), party_id=sid),
        ])


def test_1_worked_example(fresh):
    _post_bank_opened(fresh)
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    res = door.act(fresh, "get_report", {
        "report": "balance_sheet", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["asset_total"] == "5270.00"
    assert res["data"]["liability_total"] == "0.00"
    assert res["data"]["equity_total"] == "5000.00"
    assert res["data"]["provisional_profit"] == "270.00"
    assert res["data"]["unclosed_profit"] == "0.00"
    assert res["data"]["balanced"] is True
    assert res["data"]["as_of"] == "2026-03-31"
    assert res["data"]["currency"] == "USD"
    rows = res["data"]["rows"]
    assert [(r["number"], r["name"], r["amount"]) for r in rows] == [
        ("1000", "Assets", "5270.00"),
        ("1100", "Bank", "5000.00"),
        ("1200", "Accounts Receivable", "270.00"),
        ("3000", "Equity", "5000.00"),
        ("3900", "Opening Balance Equity", "5000.00"),
        ("", "Provisional Profit / Loss", "270.00"),
    ]
    assert [r["indent"] for r in rows] == [0, 1, 1, 0, 1, 0]
    assert [r["parent"] for r in rows] == [None, "1000", "1000", None, "3000", None]
    assert res["text"] == (
        "At 31 Mar 2026: assets 5,270.00, liabilities 0.00, "
        "equity 5,000.00, provisional profit 270.00.\n"
        "  1000 Assets  5,270.00\n"
        "  1100 Bank  5,000.00\n"
        "  1200 Accounts Receivable  270.00\n"
        "  3000 Equity  5,000.00\n"
        "  3900 Opening Balance Equity  5,000.00\n"
        "  Provisional Profit / Loss  270.00"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "assets", "5270.00"),
        ("total", "liabilities", "0.00"),
        ("total", "equity", "5000.00"),
        ("total", "provisional profit", "270.00"),
        ("row", "1000 Assets", "5270.00"),
        ("row", "1100 Bank", "5000.00"),
        ("row", "1200 Accounts Receivable", "270.00"),
        ("row", "3000 Equity", "5000.00"),
        ("row", "3900 Opening Balance Equity", "5000.00"),
        ("row", "Provisional Profit / Loss", "270.00"),
    ]


def test_2_equity_and_vat_income(fresh):
    _post_bank_opened(fresh, amount="1000.00")
    _post_income_with_vat(fresh, date(2026, 3, 10), "110.00", "100.00", "10.00")
    res = door.act(fresh, "get_report", {
        "report": "balance_sheet", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["asset_total"] == "1110.00"
    assert res["data"]["liability_total"] == "10.00"
    assert res["data"]["equity_total"] == "1000.00"
    assert res["data"]["provisional_profit"] == "100.00"
    assert res["data"]["unclosed_profit"] == "0.00"
    assert res["data"]["balanced"] is True


def test_3_last_fy_income_is_unclosed(fresh):
    _post_invoice(fresh, date(2025, 12, 10), "100.00")
    _post_invoice(fresh, date(2026, 3, 10), "30.00")
    res = door.act(fresh, "get_report", {
        "report": "balance_sheet", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["unclosed_profit"] == "100.00"
    assert res["data"]["provisional_profit"] == "30.00"
    assert res["data"]["asset_total"] == "130.00"
    assert res["data"]["balanced"] is True
    by_name = {r["name"]: r for r in res["data"]["rows"]}
    assert by_name["Unclosed Fiscal Years Profit / Loss"]["amount"] == "100.00"
    assert by_name["Provisional Profit / Loss"]["amount"] == "30.00"


def test_4_future_as_of_caps_at_today(fresh):
    _post_bank_opened(fresh)
    _post_invoice(fresh, date(2026, 3, 10), "270.00")
    today = door.books(fresh)["today"]
    res = door.act(fresh, "get_report", {
        "report": "balance_sheet", "as_of": "2027-01-01",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["as_of"] == today
    assert "today" in res["text"].lower()
    assert "2027" in res["text"] or "asked" in res["text"].lower()
    assert res["data"]["balanced"] is True
    assert res["data"]["asset_total"] == "5270.00"


def test_5_empty_books_answer_no_entries(fresh):
    res = door.act(fresh, "get_report", {
        "report": "balance_sheet", "as_of": "2026-03-31",
    }, _owner(fresh))
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert "No entries in that period." in res["text"]
    assert res["data"]["asset_total"] == "0.00"
    assert res["data"]["liability_total"] == "0.00"
    assert res["data"]["equity_total"] == "0.00"
    assert res["data"]["provisional_profit"] == "0.00"
    assert res["data"]["unclosed_profit"] == "0.00"
    assert res["data"]["balanced"] is True
