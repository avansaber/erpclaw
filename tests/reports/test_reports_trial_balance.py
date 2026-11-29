"""Trial balance: opening, movement and closing per account."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.masters import create_party


def _fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    return eng


def _drop(eng):
    from conftest import drop_everything

    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _acc(ctx, number):
    return ledger.account_by_number(ctx, number)["id"]


def _post_invoice(engine, posting_date, amount, customer_name="Test Customer"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == customer_name)).scalar_one_or_none()
        if pid is None:
            pid = create_party(ctx, "customer", customer_name)
        ledger.post(ctx, posting_date, "sales_invoice", new_id(), [
            ledger.Line(_acc(ctx, "1200"), debit=Decimal(amount), party_id=pid),
            ledger.Line(_acc(ctx, "4100"), credit=Decimal(amount)),
        ])


def _post_journal(engine, posting_date, debit_number, credit_number, amount):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(_acc(ctx, debit_number), debit=Decimal(amount)),
            ledger.Line(_acc(ctx, credit_number), credit=Decimal(amount)),
        ])


MARCH = {"kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"}


def test_1_worked_example():
    eng = _fresh()
    try:
        _post_invoice(eng, date(2026, 2, 15), "100.00")
        _post_invoice(eng, date(2026, 3, 10), "270.00")
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        assert res["data"]["balanced"] is True
        assert res["data"]["currency"] == "USD"
        assert res["data"]["from"] == "2026-03-01"
        assert res["data"]["to"] == "2026-03-31"
        by = {r["number"]: r for r in res["data"]["rows"]}
        assert by["1200"]["opening_debit"] == "100.00"
        assert by["1200"]["opening_credit"] == "0.00"
        assert by["1200"]["debit"] == "270.00"
        assert by["1200"]["credit"] == "0.00"
        assert by["1200"]["closing_debit"] == "370.00"
        assert by["1200"]["closing_credit"] == "0.00"
        assert by["4100"]["opening_debit"] == "0.00"
        assert by["4100"]["opening_credit"] == "100.00"
        assert by["4100"]["debit"] == "0.00"
        assert by["4100"]["credit"] == "270.00"
        assert by["4100"]["closing_debit"] == "0.00"
        assert by["4100"]["closing_credit"] == "370.00"
        assert by["1200"]["indent"] == 1
        assert by["1200"]["parent"] == "1000"
        assert by["4100"]["parent"] == "4000"
        assert res["text"] == (
            "Trial balance for March 2026 balances at 370.00.\n"
            "  1000 Assets  370.00 Dr\n"
            "  1200 Accounts Receivable  370.00 Dr\n"
            "  4000 Income  370.00 Cr\n"
            "  4100 Sales  370.00 Cr"
        )
        assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
            ("total", "closing", "370.00"),
            ("row", "1000 Assets", "370.00"),
            ("row", "1200 Accounts Receivable", "370.00"),
            ("row", "4000 Income", "370.00"),
            ("row", "4100 Sales", "370.00"),
        ]
    finally:
        _drop(eng)


def test_2_entry_in_period_and_before_from_date():
    eng = _fresh()
    try:
        _post_journal(eng, date(2026, 3, 10), "1100", "3900", "500.00")
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        assert res["data"]["balanced"] is True
        by = {r["number"]: r for r in res["data"]["rows"]}
        assert by["1100"]["debit"] == "500.00"
        assert by["1100"]["opening_debit"] == "0.00"
        assert by["1100"]["closing_debit"] == "500.00"
        assert by["3900"]["credit"] == "500.00"
        assert by["3900"]["opening_credit"] == "0.00"
        assert by["3900"]["closing_credit"] == "500.00"
        assert "balances at 500.00." in res["text"]
    finally:
        _drop(eng)

    eng = _fresh()
    try:
        _post_journal(eng, date(2026, 2, 10), "1100", "3900", "500.00")
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        assert res["data"]["balanced"] is True
        by = {r["number"]: r for r in res["data"]["rows"]}
        assert by["1100"]["opening_debit"] == "500.00"
        assert by["1100"]["debit"] == "0.00"
        assert by["1100"]["closing_debit"] == "500.00"
        assert by["3900"]["opening_credit"] == "500.00"
        assert by["3900"]["credit"] == "0.00"
        assert by["3900"]["closing_credit"] == "500.00"
        assert "balances at 500.00." in res["text"]
    finally:
        _drop(eng)


def test_3_last_fy_income_absent_this_fy_in_opening():
    eng = _fresh()
    try:
        _post_journal(eng, date(2025, 12, 10), "5200", "4100", "100.00")
        _post_journal(eng, date(2026, 2, 10), "1100", "4100", "40.00")
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        assert res["data"]["balanced"] is True
        by = {r["number"]: r for r in res["data"]["rows"]}
        assert by["4100"]["opening_credit"] == "40.00"
        assert by["4100"]["debit"] == "0.00"
        assert by["4100"]["closing_credit"] == "40.00"
        assert by["1100"]["opening_debit"] == "40.00"
        assert "5200" not in by
    finally:
        _drop(eng)


def test_4_group_row_equals_leaves():
    eng = _fresh()
    try:
        _post_journal(eng, date(2026, 2, 5), "6100", "1100", "20.00")
        _post_journal(eng, date(2026, 3, 5), "6100", "1100", "100.00")
        _post_journal(eng, date(2026, 3, 6), "6200", "1100", "50.00")
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        by = {r["number"]: r for r in res["data"]["rows"]}
        cols = ("opening_debit", "opening_credit", "debit", "credit",
                "closing_debit", "closing_credit")
        for col in cols:
            leaves = sum((Decimal(by[n][col]) for n in ("6100", "6200")), Decimal("0"))
            assert Decimal(by["6000"][col]) == leaves, col
        assert by["6000"]["opening_debit"] == "20.00"
        assert by["6000"]["debit"] == "150.00"
        assert by["6000"]["closing_debit"] == "170.00"
    finally:
        _drop(eng)


def test_5_empty_period_answers_no_entries():
    eng = _fresh()
    try:
        res = door.act(eng, "get_report", {"report": "trial_balance", "period": MARCH}, _owner(eng))
        assert res["kind"] == "read"
        assert res["data"]["rows"] == []
        assert res["data"]["balanced"] is True
        assert res["text"] == "No entries in that period."
        assert res["amounts"] == []
    finally:
        _drop(eng)
