"""A transfer through a planted caller: a bank-to-bank move, a payout from a clearing account, the clearing-account
rule, the refusals, and the TR number."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.previews import require_bank_or_clearing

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
    out = run(engine, "add_cash_account", {})
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        accounts = {n: ledger.account_by_number(ctx, n)["id"]
                    for n in ("1100", "1110", "1200", "6300")}
    return {"engine": engine, "accounts": accounts}


def move_args(books, source, destination, amount="250.00", day=DAY, memo="payout-7"):
    return {"source_id": books["accounts"][source], "destination_id": books["accounts"][destination],
            "amount": amount, "currency": "USD", "date": day, "memo": memo}


def test_a_bank_to_bank_move_posts(books):
    out = run(books["engine"], "caller_move_money", move_args(books, "1100", "1110"))
    assert out.status == "committed", out.text
    assert out.data["number"].startswith("TR-")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn)
        post = dict(conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.id == out.data["id"])).mappings().one())
        assert (post["voucher_type"], post["voucher_id"], post["memo"], post["operation_key"]) == (
            "transfer", out.data["number"], "payout-7", None)
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == post["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
        assert [(e["account_id"], e["debit"], e["credit"]) for e in entries] == [
            (books["accounts"]["1110"], Decimal("250.00"), Decimal("0")),
            (books["accounts"]["1100"], Decimal("0"), Decimal("250.00"))]
        audit = dict(conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == "make_transfer",
            m.audit_log.c.document_id == post["id"])).mappings().one())
        assert json.loads(audit["detail"])["caller"] == "caller"


def test_the_preview_binds_the_move_without_posting(books):
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn)
        before = conn.execute(select(m.posting.c.id)).all()
        out = call_service(ctx, "caller", "transfer.preview_transfer", {
            "source_id": books["accounts"]["1100"], "destination_id": books["accounts"]["1110"],
            "amount": {"value": "250.00", "currency": "USD"}, "date": DAY, "memo": "payout-7"})
        assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in out["lines"]] == [
            ("1110", "250.00", "0"), ("1100", "0", "250.00")]
        assert sorted(t for t, _ in out["read_set"]) == ["account", "account", "company", "fiscal_period"]
        rows = {row["label"]: row["value"] for row in out["card_rows"]}
        assert rows["From"].startswith("1100 ") and rows["To"].startswith("1110 ")
        assert "250.00" in rows["Amount"]
        assert conn.execute(select(m.posting.c.id)).all() == before


def test_a_payout_from_a_clearing_account_to_the_bank_posts(books):
    engine = books["engine"]
    for contract, args in (("add_account", {"name": "Stripe Clearing", "parent": "1000", "number": "1195"}),
                           ("change_account", {"account": "1195", "role": "provider_clearing"})):
        out = run(engine, contract, args)
        assert out.status == "committed", out.text
    with engine.connect() as conn:
        books["accounts"]["1195"] = ledger.account_by_number(company_ctx(conn), "1195")["id"]
    out = run(engine, "caller_move_money", move_args(books, "1195", "1100", amount="97.10", memo="po_1Q2w"))
    assert out.status == "committed", out.text
    assert out.data["number"].startswith("TR-")
    with engine.connect() as conn:
        post = dict(conn.execute(select(m.posting).where(m.posting.c.id == out.data["id"])).mappings().one())
        assert (post["voucher_type"], post["memo"]) == ("transfer", "po_1Q2w")
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == post["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
        assert [(e["account_id"], e["debit"], e["credit"]) for e in entries] == [
            (books["accounts"]["1100"], Decimal("97.10"), Decimal("0")),
            (books["accounts"]["1195"], Decimal("0"), Decimal("97.10"))]


def test_a_clearing_account_may_be_either_side():
    clearing = {"number": "2180", "name": "Stripe Clearing", "is_group": False, "frozen": False,
                "account_type": "provider_clearing"}
    bank = {"number": "1100", "name": "Bank", "is_group": False, "frozen": False, "account_type": "bank"}
    assert require_bank_or_clearing(clearing) is None
    assert require_bank_or_clearing(bank) is None


def test_a_non_bank_account_is_refused():
    for account in ({"number": "1200", "name": "Accounts Receivable", "is_group": False, "frozen": False,
                     "account_type": "receivable"},
                    {"number": "1000", "name": "Assets", "is_group": True, "frozen": False,
                     "account_type": None}):
        with pytest.raises(Refusal) as caught:
            require_bank_or_clearing(account)
        assert caught.value.code == "account_not_bank"
        assert str(caught.value) == f"{account['number']} {account['name']} is not a bank or clearing account."


def test_a_frozen_bank_account_is_refused_as_frozen():
    account = {"number": "1100", "name": "Bank", "is_group": False, "frozen": True,
               "account_type": "bank"}
    with pytest.raises(Refusal) as caught:
        require_bank_or_clearing(account)
    assert caught.value.code == "account_frozen"
    assert str(caught.value) == "1100 Bank is frozen."


def test_a_receivable_account_is_refused_on_the_card(books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts["caller_move_money"],
                          move_args(books, "1200", "1100"))
    assert caught.value.code == "account_not_bank"
    assert str(caught.value) == "1200 Accounts Receivable is not a bank or clearing account."


def test_a_future_date_is_refused(books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts["caller_move_money"],
                          move_args(books, "1100", "1110", day="2026-10-27"))
    assert caught.value.code == "future_date"


def test_the_write_outside_a_commit_is_refused(books):
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "transfer.make_transfer", {
                "source_id": books["accounts"]["1100"], "destination_id": books["accounts"]["1110"],
                "amount": {"value": "250.00", "currency": "USD"}, "date": DAY, "memo": None})
    assert caught.value.code == "service_outside_commit"
