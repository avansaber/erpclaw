"""Profit and loss on a cash basis when every imported pay run is reversed.

No run stands, so the report answers, unless an entry on an account where a reversed run owed wages may have paid
them: one that takes an amount off that account, or puts an amount on it from a bank account. Wages booked by hand,
an entry with its reversal in the period and entries long before the first pay date are not asked about.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import update

from erpclaw_core import approvals, db, door, models as m, setup
from erpclaw_core.plugins import REGISTRY, disable_plugin
from conftest import drop_everything, empty_books
from tests.opening_ways import opening_caller_plugin as caller_plugin
from tests.reports.test_cash_basis_pay_runs import _map, _reverse, _run
from tests.reports.test_profit_and_loss_cash_basis import (  # noqa: F401  (books is a fixture)
    NOV, TODAY, _approve, _leaves, _on, _pl, _report, books)

WORDS = ("{entry} of {day} is on {account}, where a pay run that is now reversed owed wages. The cash "
         "basis cannot tell if it paid them. If it did, import the run again and link the payment. For this period, "
         "use the accrual basis. Nothing was changed.")
ACCRUED = "2120 Accrued Payroll"


def _journal(books, day, debit, credit, amount="700.00"):
    return _on(books, day, "record_journal", {"date": day, "lines": [
        {"account": debit, "debit": amount, "credit": None},
        {"account": credit, "debit": None, "credit": amount}]})["data"]["number"]


def _reversed_run(books):
    _map(books)
    _reverse(books, _run(books, "2026-10-15"), "2026-10-20")


def _assert_refused(books, window, entry, day, account=ACCRUED):
    res = _report(books, window, "cash")
    assert (res["kind"], res["code"], res["text"]) == ("refusal", "cash_basis_pay_run",
                                                       WORDS.format(entry=entry, day=day, account=account)), res
    assert not res.get("data") and not res.get("figures"), res


@pytest.mark.parametrize("payroll_app", ["on", "off"])
def test_a_payment_on_an_account_of_a_reversed_run_is_refused_by_name(books, payroll_app):
    _reversed_run(books)
    _journal(books, "2026-11-01", "6110", "2120")  # wages by hand
    paid = _journal(books, "2026-11-05", "2120", "1100")
    if payroll_app == "off":
        with books[0].begin() as conn:
            disable_plugin(conn, "payroll_import")
    _assert_refused(books, NOV, paid, "2026-11-05")
    assert _leaves(_pl(books, NOV)) == {"6110": "700.00"}  # the accrual basis still answers


def test_wages_sent_back_by_the_bank_are_refused_by_name(books):
    _reversed_run(books)
    back = _journal(books, "2026-11-05", "1100", "2120")
    _assert_refused(books, NOV, back, "2026-11-05")


def test_a_payment_on_an_account_merged_into_one_of_a_reversed_run_is_refused(books):
    eng, owner, _ = books
    _reversed_run(books)
    _approve(eng, owner, "add_account", {"number": "2125", "name": "Net Pay Two", "parent": "2000"})
    paid = _journal(books, "2026-11-05", "2125", "1100")
    _approve(eng, owner, "merge_accounts", {"source": "2125", "target": "2120"})
    _assert_refused(books, NOV, paid, "2026-11-05")


def test_a_payment_on_the_account_a_reversed_run_was_merged_into_is_refused(books):
    eng, owner, _ = books
    _reversed_run(books)
    _approve(eng, owner, "add_account", {"number": "2125", "name": "Net Pay Two", "parent": "2000"})
    paid = _journal(books, "2026-11-05", "2125", "1100")
    _approve(eng, owner, "merge_accounts", {"source": "2120", "target": "2125"})  # the run's own account ends on 2125
    _assert_refused(books, NOV, paid, "2026-11-05", "2125 Net Pay Two")


@pytest.mark.parametrize("role", ["bank", "cash"])
def test_wages_put_on_the_account_from_a_bank_or_a_cash_account_are_refused(books, role):
    eng, _, _ = books
    _reversed_run(books)
    _approve(*books[:2], "add_account", {"number": "1105", "name": "Till", "parent": "1000"})
    with eng.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == "1105").values(account_type=role))
    back = _journal(books, "2026-11-05", "1105", "2120")
    _assert_refused(books, NOV, back, "2026-11-05")


def test_what_cannot_be_a_payment_of_wages_is_not_refused(books):
    _reversed_run(books)
    assert _leaves(_pl(books, NOV, "cash")) == {}  # the reversed run alone: nothing to show
    _journal(books, "2026-11-01", "6110", "2120")  # wages by hand, not paid: their cost counts
    assert _leaves(_pl(books, NOV, "cash")) == {"6110": "700.00"}
    paid = _journal(books, "2026-11-05", "2120", "1100")  # paid and undone in the period
    _on(books, "2026-11-05", "reverse_journal", {"journal": paid})
    assert _leaves(_pl(books, NOV, "cash")) == {"6110": "700.00"}


def test_wages_paid_on_another_liability_account_are_answered(books):
    eng, owner, _ = books
    _reversed_run(books)
    _approve(eng, owner, "add_account", {"number": "2130", "name": "Wages By Hand", "parent": "2000"})
    _journal(books, "2026-11-01", "6110", "2130")  # wages by hand on an account no run used
    _journal(books, "2026-11-05", "2130", "1100")  # and their payment
    assert _leaves(_pl(books, NOV, "cash")) == {"6110": "700.00"}


def test_a_payment_and_its_reversal_are_answered_together_and_refused_apart(books):
    _reversed_run(books)
    paid = _journal(books, "2026-11-05", "2120", "1100")
    _on(books, "2026-12-03", "reverse_journal", {"journal": paid})  # the reversal carries the journal's number
    _assert_refused(books, NOV, paid, "2026-11-05")  # the payment alone
    _assert_refused(books, ("2026-12-01", "2026-12-15"), paid, "2026-12-03")  # its reversal alone
    assert _report(books, ("2026-11-01", "2026-12-15"), "cash")["kind"] == "read"  # both in the period


@pytest.mark.parametrize("paid, refused", [("2026-07-14", False), ("2026-07-15", True)],
                         ids=["93_days_before", "92_days_before"])
def test_only_entries_within_92_days_before_the_first_pay_date_are_asked_about(books, paid, refused):
    _reversed_run(books)  # the first pay date is 2026-10-15
    entry = _journal(books, paid, "2120", "1100")
    window = (paid, paid)
    if refused:
        _assert_refused(books, window, entry, paid)
    else:
        assert _report(books, window, "cash")["kind"] == "read"


@pytest.fixture
def early_books(monkeypatch):
    """The books start on 2026-08-01, so an opening position falls within 92 days before the run of 2026-10-15."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Cash Basis Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-08-01"})
        caller_plugin.install(monkeypatch, eng)
        yield eng, owner, monkeypatch
    finally:
        drop_everything(eng)
        eng.dispose()


def _opening(books):
    """The real opening balances path: one posting that debits the bank and credits the wages account."""
    card = approvals.propose(books[0], REGISTRY.contracts["record_test_balances"], {"lines": [
        {"account": "1100", "debit": "700.00"}, {"account": "2120", "credit": "700.00"}]})
    assert card.status == "card", card.text
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"


@pytest.mark.parametrize("how", ["opening", "journal"])
def test_an_opening_balance_is_answered_and_the_same_lines_in_a_journal_are_refused(early_books, how):
    _map(early_books)  # the map adds 2120
    if how == "opening":
        _opening(early_books)
    else:
        entry = _journal(early_books, "2026-08-01", "1100", "2120")
    _reverse(early_books, _run(early_books, "2026-10-15"), "2026-10-20")
    window = ("2026-08-01", "2026-08-31")  # 75 days before the first pay date
    if how == "opening":
        assert _report(early_books, window, "cash")["kind"] == "read"
    else:
        _assert_refused(early_books, window, entry, "2026-08-01")


def test_the_readme_and_the_month_end_guide_say_what_the_guard_refuses():
    root = Path(__file__).resolve().parents[2]
    readme = (root / "README.md").read_text(encoding="utf-8")
    guide = (root / "docs" / "guides" / "month-end-and-year-end.md").read_text(encoding="utf-8")
    assert "When every pay run is reversed, it is also refused, by the entry's name" in readme
    assert "more than 92 days before the run's first pay date" in readme
    assert "book the wages by hand on another liability account" in guide
    assert "more than 92 days before the run's first pay date" in guide
