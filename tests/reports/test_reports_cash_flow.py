"""Cash flow report: indirect method over a period."""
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


def _ensure_customer(ctx, name="Test Customer"):
    pid = ctx.conn.execute(select(m.party.c.id).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
        m.party.c.name == name)).scalar_one_or_none()
    if pid is None:
        pid = create_party(ctx, "customer", name)
    return pid


def _add_account(engine, number, name, root, atype=None, parent="1000", side=None):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        parent_id = _acc(ctx, parent) if parent else None
        values = dict(id=new_id(), company_id=ctx.company_id, number=number, name=name,
                      root_type=root, account_type=atype, is_group=False,
                      parent_id=parent_id, frozen=False)
        if side is not None:
            values["normal_side"] = side
        conn.execute(m.account.insert().values(**values))


def _post_worked_example(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = _ensure_customer(ctx)
        ledger.post(ctx, date(2026, 3, 10), "sales_invoice", new_id(), [
            ledger.Line(_acc(ctx, "1200"), debit=Decimal("270.00"), party_id=pid),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal("270.00")),
        ])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = _ensure_customer(ctx)
        ledger.post(ctx, date(2026, 3, 11), "sales_payment", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("270.00")),
            ledger.Line(_acc(ctx, "1200"), credit=Decimal("270.00"), party_id=pid),
        ])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 12), "journal", new_id(), [
            ledger.Line(_acc(ctx, "5200"), debit=Decimal("45.00")),
            ledger.Line(_acc(ctx, "1100"), credit=Decimal("45.00")),
        ])


def _report(engine, start="2026-03-01", end="2026-03-31"):
    return door.act(engine, "get_report", {
        "report": "cash_flow",
        "period": {"kind": "from_to", "start": start, "end": end},
    }, _owner(engine))


def _by_label(rows):
    return {r["label"]: r["amount"] for r in rows}


def test_1_worked_example_exact_text(fresh):
    _post_worked_example(fresh)
    res = _report(fresh)
    assert res["kind"] == "read"
    assert res["data"]["net_change"] == "225.00"
    assert res["data"]["opening_cash"] == "0.00"
    assert res["data"]["closing_cash"] == "225.00"
    assert res["data"]["operations"] == "225.00"
    assert res["data"]["investing"] == "0.00"
    assert res["data"]["financing"] == "0.00"
    assert res["data"]["currency"] == "USD"
    assert res["data"]["from"] == "2026-03-01"
    assert res["data"]["to"] == "2026-03-31"
    rows = res["data"]["rows"]
    assert [r["label"] for r in rows] == [
        "Net profit",
        "Depreciation",
        "Net Change in Accounts Receivable",
        "Net Change in Accounts Payable",
        "Net Change in Inventory",
        "Net Change in Other Balance Sheet Accounts",
        "Net Cash from Operations",
        "Net Change in Fixed Asset",
        "Net Cash from Investing",
        "Net Change in Equity",
        "Net Cash from Financing",
        "Opening cash",
        "Net Change in Cash",
        "Closing cash",
    ]
    by = _by_label(rows)
    assert by["Net profit"] == "225.00"
    assert by["Depreciation"] == "0.00"
    assert by["Net Change in Accounts Receivable"] == "0.00"
    assert by["Net Change in Accounts Payable"] == "0.00"
    assert by["Net Change in Inventory"] == "0.00"
    assert by["Net Change in Other Balance Sheet Accounts"] == "0.00"
    assert by["Net Cash from Operations"] == "225.00"
    assert by["Net Change in Fixed Asset"] == "0.00"
    assert by["Net Cash from Investing"] == "0.00"
    assert by["Net Change in Equity"] == "0.00"
    assert by["Net Cash from Financing"] == "0.00"
    assert by["Opening cash"] == "0.00"
    assert by["Net Change in Cash"] == "225.00"
    assert by["Closing cash"] == "225.00"
    assert res["text"] == (
        "Cash flow for March 2026: operations 225.00, investing 0.00, "
        "financing 0.00, net change 225.00, closing cash 225.00.\n"
        "  Net profit  225.00\n"
        "  Depreciation  0.00\n"
        "  Net Change in Accounts Receivable  0.00\n"
        "  Net Change in Accounts Payable  0.00\n"
        "  Net Change in Inventory  0.00\n"
        "  Net Change in Other Balance Sheet Accounts  0.00\n"
        "  Net Cash from Operations  225.00\n"
        "  Net Change in Fixed Asset  0.00\n"
        "plus 6 more rows."
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "operations", "225.00"),
        ("total", "investing", "0.00"),
        ("total", "financing", "0.00"),
        ("total", "net change", "225.00"),
        ("total", "closing cash", "225.00"),
        ("row", "Net profit", "225.00"),
        ("row", "Depreciation", "0.00"),
        ("row", "Net Change in Accounts Receivable", "0.00"),
        ("row", "Net Change in Accounts Payable", "0.00"),
        ("row", "Net Change in Inventory", "0.00"),
        ("row", "Net Change in Other Balance Sheet Accounts", "0.00"),
        ("row", "Net Cash from Operations", "225.00"),
        ("row", "Net Change in Fixed Asset", "0.00"),
    ]


def test_2_loan_sale_and_depreciation_move_cash_other_and_depreciation(fresh):
    _add_account(fresh, "2400", "Loan", "liability", None, parent="2000")
    _add_account(fresh, "2200", "VAT", "liability", None, parent="2000")
    _add_account(fresh, "6400", "Depreciation", "expense", "depreciation", parent="6000")
    _add_account(fresh, "1400", "Accumulated Depreciation", "asset",
                 "accumulated_depreciation", parent="1000", side="credit")
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 10), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("1000.00")),
            ledger.Line(_acc(ctx, "2400"), credit=Decimal("1000.00")),
        ])
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 11), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("1180.00")),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal("1000.00")),
            ledger.Line(_acc(ctx, "2200"), credit=Decimal("180.00")),
        ])
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 12), "journal", new_id(), [
            ledger.Line(_acc(ctx, "6400"), debit=Decimal("100.00")),
            ledger.Line(_acc(ctx, "1400"), credit=Decimal("100.00")),
        ])
    res = _report(fresh)
    assert res["kind"] == "read"
    by = _by_label(res["data"]["rows"])
    assert res["data"]["net_change"] == "2180.00"
    assert by["Net Change in Cash"] == "2180.00"
    assert by["Net Change in Other Balance Sheet Accounts"] == "1180.00"
    assert by["Depreciation"] == "100.00"
    assert by["Net Change in Accounts Receivable"] == "0.00"
    assert by["Net Change in Accounts Payable"] == "0.00"
    assert by["Net profit"] == "900.00"
    assert by["Net Cash from Operations"] == "2180.00"
    assert res["data"]["opening_cash"] == "0.00"
    assert res["data"]["closing_cash"] == "2180.00"
    assert "2,180.00" in res["text"]


def test_3_cash_before_period_is_opening_not_double_counted(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 2, 15), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("500.00")),
            ledger.Line(_acc(ctx, "3900"), credit=Decimal("500.00")),
        ])
    _post_worked_example(fresh)
    res = _report(fresh)
    assert res["kind"] == "read"
    by = _by_label(res["data"]["rows"])
    assert res["data"]["opening_cash"] == "500.00"
    assert res["data"]["net_change"] == "225.00"
    assert res["data"]["closing_cash"] == "725.00"
    assert by["Opening cash"] == "500.00"
    assert by["Net Change in Cash"] == "225.00"
    assert by["Closing cash"] == "725.00"
    assert by["Net Change in Equity"] == "0.00"


def test_4_no_fixed_asset_or_equity_movement(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 10), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("500.00")),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal("500.00")),
        ])
    res = _report(fresh)
    assert res["kind"] == "read"
    by = _by_label(res["data"]["rows"])
    assert by["Net Change in Fixed Asset"] == "0.00"
    assert by["Net Cash from Investing"] == "0.00"
    assert by["Net Change in Equity"] == "0.00"
    assert by["Net Cash from Financing"] == "0.00"
    assert res["data"]["investing"] == "0.00"
    assert res["data"]["financing"] == "0.00"
    assert res["data"]["net_change"] == "500.00"
    assert res["data"]["closing_cash"] == "500.00"


def test_5_empty_period_with_cash_has_rows_and_opening(fresh):
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 2, 15), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("500.00")),
            ledger.Line(_acc(ctx, "3900"), credit=Decimal("500.00")),
        ])
    res = _report(fresh)
    assert res["kind"] == "read"
    assert "No entries in that period." not in res["text"]
    by = _by_label(res["data"]["rows"])
    assert len(res["data"]["rows"]) == 14
    assert by["Net profit"] == "0.00"
    assert by["Net Cash from Operations"] == "0.00"
    assert res["data"]["net_change"] == "0.00"
    assert res["data"]["opening_cash"] == "500.00"
    assert res["data"]["closing_cash"] == "500.00"
    assert by["Opening cash"] == "500.00"
    assert by["Closing cash"] == "500.00"
    assert res["amounts"], "expected recorded amounts when cash exists"


def test_5b_no_cash_movement_at_all_has_no_entries_and_no_amounts(fresh):
    res = _report(fresh)
    assert res["kind"] == "read"
    assert res["text"] == "No entries in that period."
    assert res["data"]["rows"] == []
    assert res["amounts"] == []


def test_6_cash_on_hand_name_counts_as_cash(fresh):
    _add_account(fresh, "1110", "Cash on Hand", "asset", None, parent="1000")
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 10), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1110"), debit=Decimal("200.00")),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal("200.00")),
        ])
    res = _report(fresh)
    assert res["kind"] == "read"
    by = _by_label(res["data"]["rows"])
    assert res["data"]["net_change"] == "200.00"
    assert res["data"]["closing_cash"] == "200.00"
    assert by["Net Change in Other Balance Sheet Accounts"] == "0.00"


def test_7_overlapping_chart_refuses_unbalanced(fresh):
    _add_account(fresh, "3200", "Equity Bank", "equity", "bank", parent="3000")
    with fresh.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, date(2026, 3, 10), "journal", new_id(), [
            ledger.Line(_acc(ctx, "1100"), debit=Decimal("100.00")),
            ledger.Line(_acc(ctx, "3200"), credit=Decimal("100.00")),
        ])
    res = _report(fresh)
    assert res["kind"] == "refusal"
    assert res["code"] == "cash_flow_unbalanced"
