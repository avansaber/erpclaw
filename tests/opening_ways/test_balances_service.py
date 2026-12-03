"""The opening balances service: the voucher it posts, its output, and its refusals."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import opening_caller_plugin as caller_plugin
import pytest
from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import approvals, door, ledger, models as m, opening_position
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import mark_demo
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.setup import create_company

TRIAL_BALANCE = [{"account": "1100", "debit": "20000.00"},
                 {"account": "3900", "credit": "22869.75"},
                 {"account": "3900", "debit": "2869.75"}]


@pytest.fixture
def books(monkeypatch):
    engine = empty_books()
    create_company(engine, "Balancetest Co", years=range(2026, 2029))
    mark_demo(engine)
    caller_plugin.install(monkeypatch, engine)
    yield engine
    drop_everything(engine)
    engine.dispose()


def _record(engine, lines, label="test file"):
    card = approvals.propose(engine, REGISTRY.contracts["record_test_balances"],
                             {"lines": lines, "source_label": label})
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _preview(engine, rows):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, caller_plugin.NAME, "core.preview_opening_balances",
                            caller_plugin.balances_input(ctx, rows))


def _refused(engine, rows) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _preview(engine, rows)
    return caught.value


def test_three_lines_post_one_voucher_shown_in_the_opening_columns(books):
    out = _record(books, TRIAL_BALANCE)
    assert out.data["number"] == "OP-2026-00001"
    assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in out.data["lines"]] == [
        ("1100", "20000.00", "0.00"), ("3900", "0.00", "22869.75"), ("3900", "2869.75", "0.00")]
    with books.connect() as conn:
        ctx = company_ctx(conn)
        postings = conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == "opening")).mappings().all()
        assert len(postings) == 1
        assert postings[0]["memo"] == "OP-2026-00001"
        assert postings[0]["voucher_id"] == out.data["voucher_id"]
        assert postings[0]["posting_date"] == date(2026, 1, 1)
        assert postings[0]["operation_key"] is None
        entries = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == postings[0]["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        assert [(e["debit"], e["credit"]) for e in entries] == [
            (Decimal("20000.00"), Decimal("0")),
            (Decimal("0"), Decimal("22869.75")),
            (Decimal("2869.75"), Decimal("0"))]
    res = door.act(books, "get_report", {"report": "trial_balance",
                                         "period": {"kind": "from_to", "start": "2026-03-01",
                                                    "end": "2026-03-31"}}, door.person(books))
    assert res["kind"] == "read", res
    by = {row["number"]: row for row in res["data"]["rows"]}
    assert (by["1100"]["opening_debit"], by["1100"]["opening_credit"]) == ("20000.00", "0.00")
    assert (by["3900"]["opening_debit"], by["3900"]["opening_credit"]) == ("2869.75", "22869.75")


def test_four_lines_post(books):
    out = _record(books, [{"account": "1100", "debit": "12000.00"},
                          {"account": "3900", "credit": "3000.00"},
                          {"account": "3900", "debit": "1000.00"},
                          {"account": "3900", "credit": "10000.00"}])
    assert out.data["number"] == "OP-2026-00001"
    assert len(out.data["lines"]) == 4


def test_the_preview_gives_posting_lines_card_rows_and_its_read_set(books):
    out = _preview(books, [("1100", "20000.00", None), ("3900", None, "20000.00")])
    assert (out["number"], out["voucher_id"], out["date"]) == (None, None, "2026-01-01")
    assert out["lines"] == [
        {"account_number": "1100", "account_name": "Bank", "debit": "20000.00", "credit": "0.00", "party": ""},
        {"account_number": "3900", "account_name": "Opening Balance Equity", "debit": "0.00",
         "credit": "20000.00", "party": ""}]
    assert out["card_rows"] == [{"label": "Date", "value": "2026-01-01"},
                                {"label": "1100 Bank", "value": "debit 20000.00 USD"},
                                {"label": "3900 Opening Balance Equity", "value": "credit 20000.00 USD"}]
    with books.connect() as conn:
        ctx = company_ctx(conn)
        bank, equity = (ledger.account_by_number(ctx, n)["id"] for n in ("1100", "3900"))
    rows = {(table, key) for table, key in out["read_set"]}
    assert {("company", ctx.company_id), ("posting_chain_head", ctx.company_id),
            ("account", bank), ("account", equity)} <= rows
    assert {table for table, _ in rows} == {"company", "fiscal_year", "fiscal_period", "posting_chain_head",
                                            "account"}


def test_the_write_leaves_an_audit_row_with_the_caller_and_the_source(books):
    out = _record(books, TRIAL_BALANCE, label="move-in file 7, trial-balance.csv")
    with books.connect() as conn:
        row = conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "make_opening_balances")).mappings().one()
    detail = row["detail"] if isinstance(row["detail"], dict) else json.loads(row["detail"])
    assert detail["number"] == out.data["number"]
    assert detail["calling_plugin"] == caller_plugin.NAME
    assert detail["source_label"] == "move-in file 7, trial-balance.csv"


@pytest.mark.parametrize("number", ["1200", "2100", "1300", "1910"])
def test_a_check_row_refuses(books, number):
    refusal = _refused(books, [(number, "100.00", None), ("1100", None, "100.00")])
    assert refusal.code == "check_row"
    assert " is a check row; its balance comes from " in refusal.message


def test_the_receivable_check_row_names_the_open_invoices(books):
    refusal = _refused(books, [("1100", "100.00", None), ("1200", None, "100.00")])
    assert refusal.message == "1200 Accounts Receivable is a check row; its balance comes from the open invoices."


def test_an_income_account_refuses(books):
    assert _refused(books, [("1100", "100.00", None), ("4100", None, "100.00")]).code == "opening_pl"


def test_a_locked_january_refuses(books):
    with books.begin() as conn:
        ledger.lock_through(company_ctx(conn), date(2026, 1, 31))
    assert _refused(books, [("1100", "100.00", None), ("3900", None, "100.00")]).code == "period_closed"


def test_one_line_cannot_post(books):
    assert _refused(books, [("1100", "100.00", None)]).code == "too_few_lines"


def test_after_a_hand_position_with_a_bank_line_it_refuses(books):
    card = approvals.propose(books, REGISTRY.contracts["record_opening_position"], {
        "bank_lines": [{"account": "1100", "amount": "100.00"}]})
    assert approvals.approve(books, card.approval_id, card.digest).status == "committed"
    refusal = _refused(books, [("1100", "50.00", None), ("3900", None, "50.00")])
    assert refusal.code == "open_items_by_opening"
    assert refusal.message == "The opening position already holds bank balances; import the rest by hand or wipe the books first."


def test_a_second_call_refuses(books):
    _record(books, [{"account": "1100", "debit": "5000.00"}, {"account": "3900", "credit": "5000.00"}])
    refusal = _refused(books, [("1100", "10.00", None), ("3900", None, "10.00")])
    assert refusal.code == "balances_already_imported"
    assert refusal.message == "Opening balances came from a file already (OP-2026-00001); correct a balance with a journal."
    assert refusal.message == opening_position.BALANCES_ALREADY_IMPORTED_TEXT.format("OP-2026-00001")


def test_the_write_outside_a_commit_refuses(books):
    with books.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, caller_plugin.NAME, "core.make_opening_balances",
                         caller_plugin.balances_input(ctx, [("1100", "10.00", None), ("3900", None, "10.00")]))
    assert caught.value.code == "service_outside_commit"


def test_the_preview_writes_nothing_and_takes_no_number(books):
    before = snapshot(books)
    with books.connect() as conn:
        series_before = conn.execute(select(m.number_series)).mappings().all()
    _preview(books, [("1100", "10.00", None), ("3900", None, "10.00")])
    assert changes(before, snapshot(books)) == {}
    with books.connect() as conn:
        assert conn.execute(select(m.number_series)).mappings().all() == series_before
