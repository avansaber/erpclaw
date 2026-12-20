"""A journal entry through a planted caller: an expense from account ids, the four refusals, the JE number, and an
entry on the books' start date."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service

import services_caller as caller
from service_plugins import install
from conftest import empty_books


DAY = "2026-10-20"


def run(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return approvals.approve(engine, card.approval_id, card.digest)


@pytest.fixture
def books(engine, monkeypatch):
    install(monkeypatch, engine, caller.plugin())
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        accounts = {n: ledger.account_by_number(ctx, n)["id"] for n in ("1100", "1200", "1300", "2100", "6300")}
        start = setup.books_start(ctx).isoformat()
    return {"engine": engine, "accounts": accounts, "start": start}


def entry_args(books, debit_id, credit_id, amount="45.00", day=DAY, memo="Paper"):
    return {"date": day, "memo": memo, "lines": [
        {"account_id": debit_id, "debit": amount, "credit": None},
        {"account_id": credit_id, "debit": None, "credit": amount}]}


def test_an_expense_from_account_ids_posts(books):
    out = run(books["engine"], "caller_record_entry",
              entry_args(books, books["accounts"]["6300"], books["accounts"]["1100"]))
    assert out.status == "committed", out.text
    assert out.data["number"].startswith("JE-")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn)
        post = dict(conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.id == out.data["id"])).mappings().one())
        assert (post["voucher_type"], post["voucher_id"], post["memo"], post["operation_key"]) == (
            "journal", out.data["number"], "Paper", None)
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == post["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
        assert [(e["account_id"], e["debit"], e["credit"]) for e in entries] == [
            (books["accounts"]["6300"], Decimal("45.00"), Decimal("0")),
            (books["accounts"]["1100"], Decimal("0"), Decimal("45.00"))]
        audit = dict(conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == "make_entry",
            m.audit_log.c.document_id == post["id"])).mappings().one())
        assert json.loads(audit["detail"])["caller"] == "caller"


def test_the_preview_binds_the_entry_without_posting(books):
    acc = books["accounts"]
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn)
        before = conn.execute(select(m.posting.c.id)).all()
        out = call_service(ctx, "caller", "journal.preview_entry", {
            "date": DAY, "memo": "Paper", "lines": [
                {"account_id": acc["6300"], "debit": {"value": "45.00", "currency": "USD"}, "credit": None},
                {"account_id": acc["1100"], "debit": None,
                 "credit": {"value": "45.00", "currency": "USD"}}]})
        assert [ln["account_number"] for ln in out["lines"]] == ["6300", "1100"]
        assert (out["total_debit"], out["total_credit"]) == ("45.00", "45.00")
        tables = sorted(t for t, _ in out["read_set"])
        assert tables == ["account", "account", "company", "fiscal_period"]
        assert ["company", ctx.company_id] in out["read_set"]
        rows = {row["label"]: row["value"] for row in out["card_rows"]}
        assert rows["Memo"] == "Paper" and "45.00" in rows["Total debit"]
        assert conn.execute(select(m.posting.c.id)).all() == before


def test_a_stock_account_is_refused(books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts["caller_record_entry"],
                          entry_args(books, books["accounts"]["1300"], books["accounts"]["1100"]))
    assert caught.value.code == "stock_account"


def test_a_control_account_is_refused(books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts["caller_record_entry"],
                          entry_args(books, books["accounts"]["6300"], books["accounts"]["2100"]))
    assert caught.value.code == "payable_needs_party"


def test_another_currency_is_refused(books):
    acc = books["accounts"]
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "journal.preview_entry", {
                "date": DAY, "memo": None, "lines": [
                    {"account_id": acc["6300"], "debit": {"value": "10.00", "currency": "EUR"},
                     "credit": None},
                    {"account_id": acc["1100"], "debit": None,
                     "credit": {"value": "10.00", "currency": "EUR"}}]})
    assert caught.value.code == "currency_mismatch"


def test_a_future_date_is_refused(books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts["caller_record_entry"],
                          entry_args(books, books["accounts"]["6300"], books["accounts"]["1100"],
                                     day="2026-10-27"))
    assert caught.value.code == "future_date"


def test_an_entry_on_the_books_start_date_posts(books):
    out = run(books["engine"], "caller_record_entry",
              entry_args(books, books["accounts"]["6300"], books["accounts"]["1100"], day=books["start"]))
    assert out.status == "committed", out.text
    assert out.data["number"].startswith("JE-")


def test_the_write_outside_a_commit_is_refused(books):
    acc = books["accounts"]
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "journal.make_entry", {
                "date": DAY, "memo": None, "lines": [
                    {"account_id": acc["6300"], "debit": {"value": "45.00", "currency": "USD"},
                     "credit": None},
                    {"account_id": acc["1100"], "debit": None,
                     "credit": {"value": "45.00", "currency": "USD"}}]})
    assert caught.value.code == "service_outside_commit"
