"""Reports after an account is merged into another: the merged account has no
row of its own, its lines count on the account it ends on, and a report asked
for the merged account shows the account it was merged into."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import insert

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id

NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-20"}

def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    eng = empty_books()
    create_company(eng, "Test Co")  # fiscal years 2025 to 2027, January start
    mark_demo(eng)
    owner = door.person(eng)
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _add(eng, owner, number, name, parent):
    _approve(eng, owner, "add_account", {"name": name, "parent": parent, "number": number})


def _post(eng, day, debit_number, amount):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        debit = ledger.account_by_number(ctx, debit_number)["id"]
        credit = ledger.account_by_number(ctx, "1100")["id"]
        ledger.post(ctx, day, "journal", new_id(), [
            ledger.Line(debit, debit=Decimal(amount)),
            ledger.Line(credit, credit=Decimal(amount)),
        ])


def _merge(eng, owner, source, target):
    _approve(eng, owner, "merge_accounts", {"source": source, "target": target})


def _report(eng, owner, name, **fields):
    res = door.act(eng, "get_report", {"report": name, **fields}, owner)
    assert res["kind"] == "read", res
    return res


def _standard_books(eng, owner):
    _add(eng, owner, "6020", "Travel", "6000")
    _add(eng, owner, "6030", "Supplies", "6000")
    _add(eng, owner, "1500", "Deposits Paid", "1000")
    _add(eng, owner, "1510", "Prepaid Rent", "1000")
    _post(eng, date(2026, 10, 15), "6020", "100.00")
    _post(eng, date(2026, 11, 10), "6020", "350.00")
    _post(eng, date(2026, 11, 12), "6030", "120.00")
    _post(eng, date(2026, 10, 15), "1500", "300.00")
    _post(eng, date(2026, 11, 12), "1510", "200.00")


def _merge_standard(eng, owner):
    _merge(eng, owner, "6020", "6030")
    _merge(eng, owner, "1500", "1510")


def _rows(res):
    return {r["number"]: r for r in res["data"]["rows"]}


def test_profit_and_loss_shows_the_target_with_its_merged_lines(books):
    """Test 1: profit and loss counts 6020's lines on 6030, this year and in November."""
    eng, owner = books
    _standard_books(eng, owner)
    _merge_standard(eng, owner)
    res = _report(eng, owner, "profit_and_loss")
    by = _rows(res)
    assert "6020" not in by
    assert by["6030"]["amount"] == "570.00"
    assert by["6000"]["amount"] == "570.00"
    assert res["data"]["expense_total"] == "570.00"
    assert res["data"]["profit"] == "-570.00"
    november = _report(eng, owner, "profit_and_loss", period=NOVEMBER)
    assert _rows(november)["6030"]["amount"] == "470.00"


def test_balance_sheet_shows_the_target(books):
    """Test 2: the balance sheet counts 1500's lines on 1510; the asset total is unchanged."""
    eng, owner = books
    _standard_books(eng, owner)
    before = _report(eng, owner, "balance_sheet", as_of="2026-11-20")
    _merge_standard(eng, owner)
    res = _report(eng, owner, "balance_sheet", as_of="2026-11-20")
    by = _rows(res)
    assert "1500" not in by
    assert by["1510"]["amount"] == "500.00"
    assert res["data"]["asset_total"] == before["data"]["asset_total"]


def test_account_balances_on_a_merged_account_shows_its_target(books):
    """Test 3: account balances, unnamed and named by the merged account's number and name."""
    eng, owner = books
    _standard_books(eng, owner)
    _merge_standard(eng, owner)
    res = _report(eng, owner, "account_balances", as_of="2026-11-20")
    by = _rows(res)
    assert "6020" not in by
    assert by["6030"]["balance"] == "570.00"
    assert by["6030"]["side"] == "Dr"
    for said in ("6020", "Travel"):
        asked = _report(eng, owner, "account_balances", as_of="2026-11-20", account=said)
        rows = asked["data"]["rows"]
        assert len(rows) == 1
        assert rows[0]["number"] == "6030"
        assert rows[0]["name"] == "Supplies"
        assert rows[0]["balance"] == "570.00"
        assert "6020 Travel is merged into 6030 Supplies." in asked["text"]


def test_trial_balance_shows_the_target_and_balances(books):
    """Test 4: the trial balance counts the merged lines on their targets and balances."""
    eng, owner = books
    _standard_books(eng, owner)
    before = _report(eng, owner, "trial_balance", period=NOVEMBER)
    _merge_standard(eng, owner)
    res = _report(eng, owner, "trial_balance", period=NOVEMBER)
    by = _rows(res)
    assert "6020" not in by and "1500" not in by
    assert (by["6030"]["opening_debit"], by["6030"]["debit"], by["6030"]["closing_debit"]) == \
        ("100.00", "470.00", "570.00")
    assert (by["1510"]["opening_debit"], by["1510"]["debit"], by["1510"]["closing_debit"]) == \
        ("300.00", "200.00", "500.00")
    assert res["data"]["balanced"] is True
    before_by = _rows(before)
    assert by["6000"]["closing_debit"] == before_by["6000"]["closing_debit"]
    assert by["1000"]["closing_debit"] == before_by["1000"]["closing_debit"]


def test_an_earlier_open_year_keeps_the_trial_balance_and_the_ledger_opening(books):
    """Test 5: a merged account's line in an earlier open year stays in the unclosed figure and out of the
    ledger's expense opening."""
    eng, owner = books
    _standard_books(eng, owner)
    _post(eng, date(2025, 6, 10), "6020", "80.00")
    _merge_standard(eng, owner)
    res = _report(eng, owner, "trial_balance", period=NOVEMBER)
    assert res["data"]["balanced"] is False
    assert ("Fiscal year 2025 is not closed: its loss of 80.00 is not in the income and "
            "expense openings, which is why closing credits exceed closing debits.") in res["text"]
    ledger_res = _report(eng, owner, "general_ledger", period=NOVEMBER, account="6030")
    assert ledger_res["data"]["accounts"][0]["opening"] == "100.00"


def test_general_ledger_on_a_merged_account_runs_on_its_target(books):
    """Test 6: the general ledger named by the merged account runs on its target; each line keeps its own
    account; `list_transactions` closes at the same figure."""
    eng, owner = books
    _standard_books(eng, owner)
    _merge_standard(eng, owner)
    res = _report(eng, owner, "general_ledger", period=NOVEMBER, account="6020")
    assert len(res["data"]["accounts"]) == 1
    acc = res["data"]["accounts"][0]
    assert acc["number"] == "6030" and acc["name"] == "Supplies"
    assert (acc["opening"], acc["total_debit"], acc["total_credit"], acc["closing"]) == \
        ("100.00", "470.00", "0.00", "570.00")
    lines = res["data"]["lines"]
    assert len(lines) == 2
    assert lines[0]["date"] == "2026-11-10"
    assert lines[0]["debit"] == "350.00"
    assert lines[0]["account"] == "6020" and lines[0]["account_name"] == "Travel"
    assert lines[0]["balance"] == "450.00"
    assert lines[1]["date"] == "2026-11-12"
    assert lines[1]["debit"] == "120.00"
    assert lines[1]["account"] == "6030"
    assert lines[1]["balance"] == "570.00"
    assert "6020 Travel is merged into 6030 Supplies." in res["text"]
    november_lines = [ln for ln in res["text"].split("\n") if "10 Nov 2026" in ln]
    assert november_lines and "6020" in november_lines[0]
    listed = door.act(eng, "list_transactions", {
        "account": "6030",
        "period": {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-20"}}, owner)
    assert listed["kind"] == "read", listed
    assert listed["data"]["closing"] == "570.00"
    everything = _report(eng, owner, "general_ledger", period=NOVEMBER)
    assert all(a["number"] != "6020" for a in everything["data"]["accounts"])


def test_a_chain_ends_on_the_last_target_under_its_parent(books):
    """Test 7: A into B, then B into C counts on C, under C's own group."""
    eng, owner = books
    _standard_books(eng, owner)
    with eng.begin() as conn:  # a top-level group: the add-account card always takes a parent
        ctx = company_ctx(conn)
        conn.execute(insert(m.account).values(
            id=new_id(), company_id=ctx.company_id, number="6400", name="Office",
            root_type="expense", account_type=None, is_group=True, parent_id=None,
            frozen=False, normal_side="debit"))
    _add(eng, owner, "6040", "Meals", "6400")
    _post(eng, date(2026, 11, 13), "6040", "30.00")
    _merge(eng, owner, "6020", "6030")
    _merge(eng, owner, "6030", "6040")
    res = _report(eng, owner, "profit_and_loss")
    by = _rows(res)
    assert "6020" not in by and "6030" not in by
    assert by["6040"]["amount"] == "600.00"
    assert by["6400"]["amount"] == "600.00"
    assert "6000" not in by
    assert res["data"]["expense_total"] == "600.00"
    group = _report(eng, owner, "general_ledger", period=NOVEMBER, account="6000")
    assert all(a["number"] not in ("6020", "6030") for a in group["data"]["accounts"])
    assert all(ln["account"] not in ("6020", "6030") for ln in group["data"]["lines"])


def test_cash_flow_reads_as_before_a_merge(books):
    """Test 8: cash flow gives the same rows before and after the merges."""
    eng, owner = books
    _standard_books(eng, owner)
    before_month = _report(eng, owner, "cash_flow", period=NOVEMBER)
    before_year = _report(eng, owner, "cash_flow")
    _merge_standard(eng, owner)
    after_month = _report(eng, owner, "cash_flow", period=NOVEMBER)
    after_year = _report(eng, owner, "cash_flow")
    assert after_month["data"]["rows"] == before_month["data"]["rows"]
    assert after_year["data"]["rows"] == before_year["data"]["rows"]


def test_an_archived_account_keeps_its_own_row(books):
    """Test 9: an archived account that is not merged keeps its own row."""
    eng, owner = books
    _add(eng, owner, "6010", "Fuel", "6000")
    _post(eng, date(2026, 11, 11), "6010", "40.00")
    _approve(eng, owner, "change_account", {"account": "6010", "archived": True})
    res = _report(eng, owner, "profit_and_loss")
    by = _rows(res)
    assert by["6010"]["amount"] == "40.00"
    assert by["6010"]["name"] == "Fuel"


def test_cash_basis_profit_and_loss_shows_the_target(books):
    """Test 10: profit and loss on a cash basis counts 6020's journal lines on 6030, as the accrual basis does."""
    eng, owner = books
    _standard_books(eng, owner)
    _merge_standard(eng, owner)
    res = _report(eng, owner, "profit_and_loss", basis="cash")
    assert res["data"]["basis"] == "cash"
    by = _rows(res)
    assert "6020" not in by
    assert by["6030"]["amount"] == "570.00"
    assert by["6000"]["amount"] == "570.00"
    assert res["data"]["expense_total"] == "570.00"
    november = _report(eng, owner, "profit_and_loss", basis="cash", period=NOVEMBER)
    assert "6020" not in _rows(november)
    assert _rows(november)["6030"]["amount"] == "470.00"
