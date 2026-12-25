"""Profit and loss on a cash basis counts wages when they are paid.

A payment on a wage account says what it paid, by answers on the link card: a pay run, the opening balance, wages
booked by hand, or more than was owed. A run and wages by hand count their cost by the share paid; what is paid
above what is owed is named "Wages paid, more than owed" and is no cost. An answer lives from the day of its payment
to the day of its undo. The report refuses only while a part of a payment has no answer, or for what it cannot
tell (a moved line, an entry with a credit on another account, a reversal over the border of the period).
"""
from __future__ import annotations

import sys
import types
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_payroll_import import tables as pt
from erpclaw_reports import cash_wages, shared
from erpclaw_reports.cash_basis import _Books
from tests.opening_ways import opening_caller_plugin as caller_plugin
from tests.pos.scenarios import Counter
from tests.reports.test_profit_and_loss_cash_basis import (  # noqa: F401  (books is a fixture)
    NOV, OCT, TODAY, _approve, _leaves, _on, _pl, _report, books)

BOTH = (OCT[0], NOV[1])
MID = ("2026-11-02", "2026-11-04")
PROVIDER = "Acme Payroll"
CODES = [("GROSS", "6110"), ("ER_TAX", "6120"), ("NET", "2120"), ("TAX", "2130")]
ADDS = [{"number": "6110", "name": "Salaries and Wages", "parent": "6000"},
        {"number": "6120", "name": "Payroll Taxes", "parent": "6000"},
        {"number": "2120", "name": "Net Pay", "parent": "2000"},
        {"number": "2130", "name": "Withholding Payable", "parent": "2000"}]
SMALL = ("1000.00", "0", "750.00", "250.00")  # gross, the firm's tax, net, withheld
BIG = ("5000.00", "382.51", "3911.37", "1471.14")
REFUSED = "refused"
OVER = "Wages paid, more than owed"


def _map(books, codes=CODES, adds=ADDS, provider=PROVIDER):
    Counter(books[0]).enable("payroll_import")
    _on(books, "2026-10-01", "set_payroll_map", {
        "provider": provider, "add_accounts": adds, "rows": [{"code": code, "account": a} for code, a in codes]})


def _account(books, number, name, parent):
    _approve(*books[:2], "add_account", {"number": number, "name": name, "parent": parent})


def _run(books, day, run_id="R-1", amounts=SMALL, provider=PROVIDER, net="NET"):
    gross, firm, net_pay, tax = amounts
    lines = [{"code": "GROSS", "debit": gross}, {"code": net, "credit": net_pay}]
    if Decimal(firm):
        lines.insert(1, {"code": "ER_TAX", "debit": firm})
    if Decimal(tax):
        lines.append({"code": "TAX", "credit": tax})
    return _on(books, day, "import_pay_run", {
        "provider": provider, "run_id": run_id, "pay_date": day, "period_start": "2026-10-01",
        "period_end": "2026-10-15", "lines": lines})["data"]["number"]


def _pay(books, day, *parts, credit="1100"):
    """A journal entry that pays: a debit for each (account, amount), the money off the bank."""
    total = sum((Decimal(amount) for _, amount in parts), Decimal(0))
    lines = [{"account": a, "debit": amount, "credit": None} for a, amount in parts]
    lines.append({"account": credit, "debit": None, "credit": str(total)})
    return _on(books, day, "record_journal", {"date": day, "lines": lines})["data"]["number"]


def _journal(books, day, debit, credit, amount):
    return _on(books, day, "record_journal", {"date": day, "lines": [
        {"account": debit, "debit": amount, "credit": None},
        {"account": credit, "debit": None, "credit": amount}]})["data"]["number"]


def _link(books, entry, account="2120", amount=None, **said):
    fields = {"entry": entry, "account": account, **said}
    if amount is not None:
        fields["amount"] = amount
    return _approve(*books[:2], "link_pay_run_payment", fields)


def _unlink(books, entry, **said):
    return _approve(*books[:2], "unlink_pay_run_payment", {"entry": entry, **said})


def _undo(books, day, entry):
    _on(books, day, "reverse_journal", {"journal": entry, "date": day})


def _wages(books, window):
    """(wages, more than owed) of the window, or "refused"; every answer explains the whole change of money."""
    res = _report(books, window, "cash")
    if res["kind"] == "refusal":
        assert res["code"] == "cash_basis_pay_run", res
        return REFUSED
    assert res["kind"] == "read", res
    assert res["data"]["difference"] == "0.00", res["text"]
    rows = _leaves(res)
    wages = sum((Decimal(rows.get(a, "0")) for a in ("6110", "6120")), Decimal(0))
    over = -sum((Decimal(x["amount"]) for x in res["data"]["left_out"] if x["name"] == OVER), Decimal(0))
    return (wages, over)


def _refusal(books, action, fields) -> tuple[str, str]:
    with pytest.raises(Refusal) as caught:
        approvals.propose(books[0], REGISTRY.contracts[action], fields)
    return caught.value.code, caught.value.args[0]


def _figures(books, windows):
    return [_wages(books, w) for w in windows]


def _d(*pairs):
    return [REFUSED if p == REFUSED else (Decimal(p[0]), Decimal(p[1])) for p in pairs]


# ---------------------------------------------------------------- the six cases worked out by hand

def _overpaid(books):
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    _link(books, paid, amount="750.00", run=run, rest="more_than_owed")


def _paid_again(books):
    run = _run(books, "2026-10-15")
    first = _pay(books, "2026-10-28", ("2120", "750.00"))
    _link(books, first, amount="750.00", run=run)
    again = _pay(books, "2026-11-02", ("2120", "750.00"))
    _undo(books, "2026-11-05", first)
    _link(books, again, amount="750.00", run=run)


def _other_cost(books):
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "750.00"), ("6110", "50.00"))
    _link(books, paid, amount="750.00", run=run)


def _advance(books):
    _account(books, "1350", "Staff Advances", "1000")
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "750.00"), ("1350", "50.00"))
    _link(books, paid, amount="750.00", run=run)


def _entered_twice(books):
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "750.00"))
    _link(books, paid, amount="750.00", run=run)
    copy = _pay(books, "2026-10-17", ("2120", "750.00"))
    _link(books, copy, rest="more_than_owed")
    _undo(books, "2026-11-10", copy)


def _used_by_the_next_run(books):
    first = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    _link(books, paid, amount="750.00", run=first)
    second = _run(books, "2026-11-04", run_id="R-2")
    _link(books, paid, amount="50.00", run=second)
    _link(books, _pay(books, "2026-11-06", ("2120", "700.00")), amount="700.00", run=second)


@pytest.mark.parametrize("build, windows, want", [
    (_overpaid, (OCT, NOV, BOTH), _d(("750.00", "50.00"), ("0", "0"), ("750.00", "50.00"))),
    (_paid_again, (OCT, NOV, BOTH, MID), _d(("750.00", "0"), ("0", "0"), ("750.00", "0"), ("0", "750.00"))),
    (_other_cost, (OCT, NOV, BOTH), _d(("800.00", "0"), ("0", "0"), ("800.00", "0"))),
    (_advance, (OCT, NOV, BOTH), _d(("750.00", "0"), ("0", "0"), ("750.00", "0"))),
    (_entered_twice, (OCT, NOV, BOTH), _d(("750.00", "750.00"), ("0", "-750.00"), ("750.00", "0"))),
    (_used_by_the_next_run, (OCT, NOV, BOTH), _d(("800.00", "0"), ("700.00", "0"), ("1500.00", "0"))),
], ids=["800_left_the_bank", "paid_again_first_undone", "other_cost_in_the_entry", "advance_in_the_entry",
        "entered_twice_copy_undone", "too_much_used_by_the_next_run"])
def test_the_cases_worked_out_by_hand(books, build, windows, want):
    _map(books)
    build(books)
    assert _figures(books, windows) == want


def test_an_advance_in_the_payment_stands_on_its_own_account(books):
    _map(books)
    _advance(books)
    res = _pl(books, OCT, "cash")
    assert {x["number"]: x["amount"] for x in res["data"]["left_out"]}["1350"] == "-50.00"


# ---------------------------------------------------------------- the twelve known wrong cases of earlier rounds

N, T = "3911.37", "1471.14"  # the net pay and the tax withheld of the big run


def _paid_big(books, day="2026-10-16"):
    run = _run(books, "2026-10-15", amounts=BIG)
    net = _pay(books, day, ("2120", N))
    tax = _pay(books, day, ("2130", T))
    _link(books, net, amount=N, run=run)
    _link(books, tax, "2130", amount=T, run=run)
    return run, net


def _opening(books, amount):
    eng, _, monkeypatch = books
    caller_plugin.install(monkeypatch, eng)
    card = approvals.propose(eng, REGISTRY.contracts["record_test_balances"], {"lines": [
        {"account": "1100", "debit": amount}, {"account": "2120", "credit": amount}]})
    assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"


def _left_behind(books, paid="2026-10-16"):
    """A run paid on 2120, its link taken back as the door asks, the run reversed on 20 Oct 2026."""
    run = _run(books, "2026-10-15", amounts=BIG)
    if paid < "2026-10-20":
        net = _pay(books, paid, ("2120", N))
        _link(books, net, amount=N, run=run)
        _unlink(books, net, run=run)
    _on(books, "2026-10-20", "reverse_pay_run", {"run": run, "reversal_date": "2026-10-20"})
    if paid >= "2026-10-20":
        _pay(books, paid, ("2120", N))


def _again(books, pay_tax=True):
    """The run imported again, now with its net pay on 2125 by a new map, and its tax paid on 5 Nov 2026."""
    _map(books, codes=[("GROSS", "6110"), ("ER_TAX", "6120"), ("NET", "2125"), ("TAX", "2130")],
         adds=[{"number": "2125", "name": "Net Pay Two", "parent": "2000"}])
    run = _run(books, "2026-10-15", run_id="R-1b", amounts=BIG)
    if pay_tax:
        _link(books, _pay(books, "2026-11-05", ("2130", T)), "2130", amount=T, run=run)
    return run


def _k_accrual_reversed(books):
    _journal(books, "2026-10-31", "6110", "2120", "1000.00")
    _undo(books, "2026-11-01", _journal(books, "2026-10-31", "6110", "2120", "1000.00"))
    run = _run(books, "2026-11-05", amounts=BIG)
    _link(books, _pay(books, "2026-11-06", ("2120", N)), amount=N, run=run)
    _link(books, _pay(books, "2026-11-06", ("2130", T)), "2130", amount=T, run=run)


def _k_income_reversed(books):
    _undo(books, "2026-11-01", _journal(books, "2026-10-20", "2120", "4100", "100.00"))
    _paid_big(books)


def _k_credit_takes_back(books):
    _account(books, "1350", "Staff Advances", "1000")
    _paid_big(books)
    _journal(books, "2026-10-20", "1350", "2120", N)


def _k_moved_with_the_app_off(books):
    _account(books, "1350", "Staff Advances", "1000")
    _, net = _paid_big(books)
    with books[0].begin() as conn:
        disable_plugin(conn, "payroll_import")
    _on(books, "2026-10-20", "recategorize_transaction", {"voucher": net, "line": 1, "account": "1350"})
    Counter(books[0]).enable("payroll_import")


def _k_bank_side_moved(books):
    _account(books, "2550", "Owner Loan", "2000")
    run = _run(books, "2026-10-15", amounts=BIG)
    net = _pay(books, "2026-10-16", ("2120", N))
    _on(books, "2026-10-20", "recategorize_transaction", {"voucher": net, "line": 2, "account": "2550"})
    assert _refusal(books, "link_pay_run_payment", {"run": run, "entry": net, "account": "2120", "amount": N})[0] \
        == "pay_entry_moved"


def _k_paid_at_import_reversed(books):
    _map(books, codes=[("GROSS", "6110"), ("BANKNET", "1100"), ("TAX", "2130")], adds=[], provider="Bank Payroll")
    run = _run(books, "2026-10-15", amounts=("5000.00", "0", "4000.00", "1000.00"), provider="Bank Payroll",
               net="BANKNET")
    _on(books, "2026-11-10", "reverse_pay_run", {"run": run, "reversal_date": "2026-11-10"})


def _k_opening_hides(books):
    _opening(books, "5000.00")
    _left_behind(books)
    _again(books)


def _k_later_accrual(books, day="2026-10-25"):
    if day < "2026-10-15":
        _journal(books, day, "6110", "2120", "4000.00")
    _left_behind(books)
    if day > "2026-10-15":
        _journal(books, day, "6110", "2120", "4000.00")
    _again(books, pay_tax=False)


def _k_earlier_accrual(books):
    _k_later_accrual(books, "2026-10-02")


def _k_equal_opening(books):
    _opening(books, N)
    _left_behind(books)
    _again(books)


def _k_sent_back(books):
    _left_behind(books)
    _journal(books, "2026-10-21", "1100", "2120", N)
    run = _again(books, pay_tax=False)
    _link(books, _pay(books, "2026-11-02", ("2125", N)), account="2125", amount=N, run=run)


def _k_same_as_last_month(books):
    _journal(books, "2026-10-05", "6110", "2120", N)
    _left_behind(books, paid="2026-11-02")
    _again(books, pay_tax=False)


WHOLE = ("5382.51", "0")
KNOWN = [  # the case, and (wages, more than owed) or refused for October, November and both: never a wrong figure
    (_k_accrual_reversed, _d(("0", "0"), WHOLE, WHOLE)),
    (_k_income_reversed, _d(REFUSED, REFUSED, WHOLE)),
    (_k_credit_takes_back, _d(REFUSED, REFUSED, REFUSED)),
    (_k_moved_with_the_app_off, _d(REFUSED, REFUSED, REFUSED)),
    (_k_bank_side_moved, _d(REFUSED, REFUSED, REFUSED)),
    (_k_paid_at_import_reversed, _d(REFUSED, REFUSED, ("0", "0"))),
    (_k_opening_hides, _d(REFUSED, REFUSED, REFUSED)),
    (_k_later_accrual, _d(REFUSED, REFUSED, REFUSED)),
    (_k_earlier_accrual, _d(REFUSED, REFUSED, REFUSED)),
    (_k_equal_opening, _d(REFUSED, REFUSED, REFUSED)),
    (_k_sent_back, _d(REFUSED, REFUSED, REFUSED)),
    (_k_same_as_last_month, _d(("0", "0"), REFUSED, REFUSED)),
]


@pytest.mark.parametrize("build, want", KNOWN, ids=[
    "accrual_reversed_over_the_month_end", "income_on_a_wage_account_reversed", "a_credit_takes_a_payment_back",
    "payment_moved_with_the_app_off", "bank_side_moved_then_linked", "paid_at_import_reversed_next_month",
    "opening_hides_a_payment_left_behind", "later_accrual_hides_it", "earlier_accrual_hides_it",
    "payment_equals_the_old_wages", "bank_sent_wages_back", "payment_equals_last_months_hand_wages"])
def test_the_known_wrong_cases_are_right_or_refused(books, build, want):
    _map(books)
    build(books)
    assert _figures(books, (OCT, NOV, BOTH)) == want


# ---------------------------------------------------------------- the words, and a part with no answer

def test_one_entry_for_two_runs_with_one_answer_is_refused_by_name(books):
    _map(books)
    first = _run(books, "2026-10-15", amounts=("600.00", "0", "600.00", "0"))
    _run(books, "2026-10-15", run_id="R-2", amounts=("400.00", "0", "400.00", "0"))
    paid = _pay(books, "2026-10-16", ("2120", "1000.00"))
    _link(books, paid, amount="600.00", run=first)
    res = _report(books, OCT, "cash")
    assert (res["kind"], res["code"]) == ("refusal", "cash_basis_pay_run"), res
    assert res["text"] == (
        f"{paid} of 16 Oct 2026 took 1,000.00 off 2120 Net Pay. The books know what 600.00 of it paid. Ask the "
        "owner what the other 400.00 paid: a pay run, the opening balance, wages booked by hand, or more than was "
        "owed. Then link it. Nothing was changed.")
    assert _wages(books, NOV) == REFUSED  # it stands on the evening before November too


def test_a_link_made_before_with_a_rest_is_asked_once_then_right(books):
    _map(books)
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    linked = _link(books, paid, amount="750.00", run=run)
    assert linked["data"]["no_answer"] == "50.00"
    assert f"50.00 USD of {paid} on 2120 Net Pay has no answer yet." in linked["text"], linked["text"]
    assert _figures(books, (OCT, BOTH)) == [REFUSED, REFUSED]
    card = approvals.propose(books[0], REGISTRY.contracts["link_pay_run_payment"],
                             {"entry": paid, "account": "2120", "rest": "more_than_owed"})
    assert card.status == "card", card.text
    lines = dict(card.card["lines"])
    assert lines["More than owed"] == "50.00"
    assert lines["Rest"] == (f"{paid} took 800.00 off 2120 Net Pay. 750.00 of it has an answer already. The other "
                             "50.00: more than owed. It is no cost. The cash report names it.")
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"
    assert _figures(books, (OCT, NOV, BOTH)) == _d(("750.00", "50.00"), ("0", "0"), ("750.00", "50.00"))


def test_the_link_card_names_the_rest_in_the_same_step(books):
    _map(books)
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    card = approvals.propose(books[0], REGISTRY.contracts["link_pay_run_payment"], {
        "run": run, "entry": paid, "account": "2120", "amount": "750.00", "rest": "more_than_owed"})
    assert card.status == "card", card.text
    assert dict(card.card["lines"])["Rest"] == (
        f"{paid} took 800.00 off 2120 Net Pay. {run} owes 750.00. The other 50.00: more than owed. It is no cost. "
        "The cash report names it.")
    assert _refusal(books, "link_pay_run_payment", {
        "run": run, "entry": paid, "account": "2120", "amount": "700.00", "rest": "more_than_owed"}) == (
        "pay_rest_owed", (
        f"{run} still owes 50.00 on 2120 Net Pay after 700.00, so the rest is not more than owed. Link all that it "
        "owes, or leave out rest."))


def test_a_rest_alone_takes_no_amount(books):
    _map(books)
    _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "50.00"))
    assert _refusal(books, "link_pay_run_payment", {
        "entry": paid, "account": "2120", "amount": "20.00", "rest": "more_than_owed"}) == ("pay_bad_amount", (
        "The rest is all of the entry on that account that has no answer yet, so it takes no amount. Leave out "
        "amount, or name the pay run (run) or what else was owed (owed) that it paid."))


def test_the_rest_taken_back_and_linked_to_the_next_run_changes_october(books):
    _map(books)
    first = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    _link(books, paid, amount="750.00", run=first, rest="more_than_owed")
    assert _wages(books, OCT) == (Decimal("750.00"), Decimal("50.00"))
    second = _run(books, "2026-11-04", run_id="R-2")
    _unlink(books, paid, rest="more_than_owed", account="2120")
    assert _wages(books, OCT) == REFUSED  # asked again
    card = approvals.propose(books[0], REGISTRY.contracts["link_pay_run_payment"],
                             {"run": second, "entry": paid, "account": "2120", "amount": "50.00"})
    assert dict(card.card["lines"])["Cash report"] == ("The cash report counts this on 16 Oct 2026, the day it was "
                                                       "paid, so its report of October 2026 changes.")
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"
    assert _wages(books, OCT) == (Decimal("800.00"), Decimal("0"))  # it counts on the day it was paid


# ---------------------------------------------------------------- undo

def test_a_paid_entry_is_undone_with_its_card_and_answered_again(books):
    _map(books)
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-28", ("2120", "750.00"))
    _link(books, paid, amount="750.00", run=run)
    card = approvals.propose(books[0], REGISTRY.contracts["reverse_journal"], {"journal": paid, "date": "2026-11-05"})
    assert card.status == "card", card.text
    assert dict(card.card["lines"])["Wages"] == f"{paid} paid {run}. From 5 Nov 2026 this pay run owes 750.00 again."
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"
    # The answer lives with the entry: October keeps its wages, November takes them off.
    assert _figures(books, (OCT, NOV, BOTH)) == _d(("750.00", "0"), ("-750.00", "0"), ("0", "0"))
    _unlink(books, paid, run=run)
    assert _figures(books, (OCT, NOV)) == [REFUSED, REFUSED]  # the entry stood in October with no answer
    _link(books, paid, amount="750.00", run=run)  # the answer again: the run owes it in full, as the entry is undone
    assert _figures(books, (OCT, NOV, BOTH)) == _d(("750.00", "0"), ("-750.00", "0"), ("0", "0"))


def _undo_card(books, entry, day):
    card = approvals.propose(books[0], REGISTRY.contracts["reverse_journal"], {"journal": entry, "date": day})
    assert card.status == "card", card.text
    return card, [text for label, text in card.card["lines"] if label == "Wages"]


def test_an_entry_with_a_rest_of_more_than_owed_is_undone_with_a_line_for_each_part(books):
    _map(books)
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "800.00"))
    _link(books, paid, amount="750.00", run=run, rest="more_than_owed")
    card, lines = _undo_card(books, paid, "2026-11-05")
    assert lines == [f"{paid} paid {run}. From 5 Nov 2026 this pay run owes 750.00 again.",
                     f"{paid} paid 50.00 more than was owed. From 5 Nov 2026 the cash report no longer names it."]
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"
    assert _figures(books, (OCT, NOV, BOTH)) == _d(("750.00", "50.00"), ("-750.00", "-50.00"), ("0", "0"))


def test_an_entry_that_paid_two_runs_is_undone_with_a_line_for_each_run(books):
    _map(books)
    first = _run(books, "2026-10-15", amounts=("600.00", "0", "600.00", "0"))
    second = _run(books, "2026-10-15", run_id="R-2", amounts=("400.00", "0", "400.00", "0"))
    paid = _pay(books, "2026-10-16", ("2120", "1000.00"))
    _link(books, paid, amount="600.00", run=first)
    _link(books, paid, amount="400.00", run=second)
    card, lines = _undo_card(books, paid, "2026-11-05")
    assert lines == [f"{paid} paid {first}. From 5 Nov 2026 this pay run owes 600.00 again.",
                     f"{paid} paid {second}. From 5 Nov 2026 this pay run owes 400.00 again."]
    assert approvals.approve(books[0], card.approval_id, card.digest).status == "committed"
    assert _figures(books, (OCT, NOV, BOTH)) == _d(("1000.00", "0"), ("-1000.00", "0"), ("0", "0"))


def test_a_run_is_not_reversed_while_an_undone_payment_names_it(books):
    _map(books)
    run = _run(books, "2026-10-15")
    paid = _pay(books, "2026-10-16", ("2120", "750.00"))
    _link(books, paid, amount="750.00", run=run)
    _undo(books, "2026-11-05", paid)
    assert _refusal(books, "reverse_pay_run", {"run": run}) == ("held_by_payment", (
        f"{run} is paid by {paid}, so it cannot be reversed. Take back the link of {paid} first, then reverse the "
        "pay run."))
    _unlink(books, paid, run=run)
    _on(books, "2026-11-10", "reverse_pay_run", {"run": run, "reversal_date": "2026-11-10"})


# ---------------------------------------------------------------- wages by hand, old wages

def test_wages_booked_by_hand_count_when_they_are_paid_and_hold_their_entry(books):
    _map(books)
    _run(books, "2026-10-15")
    by_hand = _journal(books, "2026-10-01", "6110", "2120", "700.00")
    paid = _pay(books, "2026-11-05", ("2120", "700.00"))
    linked = _link(books, paid, amount="700.00", owed=by_hand)
    assert linked["text"] == (f"{paid} paid 700.00 USD of the wages of {by_hand} on 2120 Net Pay. Still open there: "
                              "0.00 USD.")
    assert _figures(books, (OCT, NOV)) == _d(("0", "0"), ("700.00", "0"))
    assert _refusal(books, "reverse_journal", {"journal": by_hand}) == ("held_by_pay_run", (
        f"{by_hand} booked wages that {paid} pays, so it cannot be undone. Take back the answer of {paid} that "
        f"names {by_hand} first, then undo the journal."))


def _held(books):
    """Entries that standing answers name: a payment of more than owed only, a payment of a run with a rest of
    more than owed, wages booked by hand, and the payment of those wages."""
    _account(books, "1350", "Staff Advances", "1000")
    run = _run(books, "2026-10-15")
    over = _pay(books, "2026-10-16", ("2120", "50.00"))
    _link(books, over, rest="more_than_owed")
    both = _pay(books, "2026-10-20", ("2120", "800.00"))
    _link(books, both, amount="750.00", run=run, rest="more_than_owed")
    by_hand = _journal(books, "2026-10-01", "6110", "2120", "700.00")
    paid = _pay(books, "2026-11-05", ("2120", "700.00"))
    _link(books, paid, amount="700.00", owed=by_hand)
    return {"run": run, "over": over, "both": both, "by_hand": by_hand, "paid": paid}


@pytest.mark.parametrize("held, words", [
    ("over", "Line {line} of {over} belongs to a payment that pays more than was owed, so it cannot be moved. Take "
             "back the answer of {over} first, then move the line."),
    ("both", "Line {line} of {both} belongs to a payment that pays wages of pay run {run} and more than was owed, so "
             "it cannot be moved. Take back the answers of {both} first, then move the line."),
    ("by_hand", "Line {line} of {by_hand} booked wages that {paid} pays, so it cannot be moved. Take back the answer "
                "of {paid} that names {by_hand} first, then move the line."),
    ("paid", "Line {line} of {paid} belongs to a payment that pays wages of {by_hand}, so it cannot be moved. Take "
             "back the answer of {paid} first, then move the line."),
], ids=["more_than_owed_only", "run_and_more_than_owed", "wages_by_hand", "payment_of_wages_by_hand"])
def test_a_line_is_not_moved_while_an_answer_names_its_entry(books, held, words):
    _map(books)
    entries = _held(books)
    for line in (1, 2):
        assert _refusal(books, "recategorize_transaction", {
            "voucher": entries[held], "line": line, "account": "1350"}) == (
            "held_by_pay_run", words.format(line=line, **entries))


@pytest.fixture
def old_wages(books):
    """Books that start with 3,000.00 of wages owed, a run of October paid, and the old wages paid on 20 Oct 2026."""
    eng, _, monkeypatch = books
    caller_plugin.install(monkeypatch, eng)
    _map(books)
    card = approvals.propose(eng, REGISTRY.contracts["record_test_balances"], {"lines": [
        {"account": "1100", "debit": "3000.00"}, {"account": "2120", "credit": "3000.00"}]})
    assert card.status == "card", card.text
    assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
    run = _run(books, "2026-10-15")
    _link(books, _pay(books, "2026-10-16", ("2120", "750.00")), amount="750.00", run=run)
    _link(books, _pay(books, "2026-10-20", ("2120", "3000.00")), amount="3000.00", owed="opening")
    return books


def test_old_wages_without_the_answer_yes_stand_in_the_left_out_list(old_wages):
    res = _pl(old_wages, OCT, "cash")
    assert _leaves(res) == {"6110": "750.00"}
    assert {x["name"]: x["amount"] for x in res["data"]["left_out"]}["Old wages"] == "-3000.00"
    assert res["data"]["difference"] == "0.00"


def _answer_earlier_books(monkeypatch, answer):
    """The newest answer about the earlier books, as the core gives it: `cash` and `wage_account_id`."""
    module = types.ModuleType("erpclaw_core.earlier_books")
    module.earlier_books = lambda ctx: answer
    monkeypatch.setitem(sys.modules, "erpclaw_core.earlier_books", module)


@pytest.mark.parametrize("cash, named, want", [
    (True, True, {"6110": "750.00", "6190": "3000.00"}),
    (False, True, {"6110": "750.00"}),
    (True, False, {"6110": "750.00"}),
    (None, False, {"6110": "750.00"}),
], ids=["yes", "no", "yes_with_no_account", "no_answer"])
def test_old_wages_count_on_their_own_cost_account_only_with_the_answer_yes(old_wages, monkeypatch, cash, named,
                                                                             want):
    _account(old_wages, "6190", "Old Wages", "6000")
    with old_wages[0].connect() as conn:
        ctx = company_ctx(conn)
        account = next(a["id"] for a in shared.load_all_accounts(ctx) if a["number"] == "6190")
    _answer_earlier_books(monkeypatch, None if cash is None else types.SimpleNamespace(
        cash=cash, wage_account_id=account if named else None))
    res = _pl(old_wages, OCT, "cash")
    assert _leaves(res) == want
    left = {x["name"]: x["amount"] for x in res["data"]["left_out"]}
    assert left.get("Old wages") == (None if "6190" in want else "-3000.00")
    assert res["data"]["difference"] == "0.00"


# ---------------------------------------------------------------- the app off, the indexes

def test_with_the_payroll_app_off_a_run_is_refused_and_books_without_one_are_not(books):
    _map(books)
    with books[0].begin() as conn:
        disable_plugin(conn, "payroll_import")
    _journal(books, "2026-10-05", "6110", "1100", "40.00")
    assert _leaves(_pl(books, OCT, "cash")) == {"6110": "40.00"}  # no run: as before
    Counter(books[0]).enable("payroll_import")
    run = _run(books, "2026-10-15")
    _link(books, _pay(books, "2026-10-16", ("2120", "750.00")), amount="750.00", run=run)
    with books[0].begin() as conn:
        disable_plugin(conn, "payroll_import")
    res = _report(books, OCT, "cash")  # the books hold what each payment paid only in that app: switch it on
    assert (res["kind"], res["plugin"], res["next_action"]) == ("switch_on", "payroll_import", "switch_on_plugin"), res
    with books[0].connect() as conn, pytest.raises(Refusal) as caught:
        ctx = company_ctx(conn)
        cash_wages.wages(ctx, _Books(ctx), date(2026, 10, 1), date(2026, 10, 31))
    assert (caught.value.code, caught.value.args[0]) == ("plugin_not_enabled", (
        "Profit and loss on a cash basis needs the payroll import app, which is off in these books. Nothing was "
        "changed."))


def test_one_standing_answer_for_each_payment_and_account_in_both_indexes(books):
    _map(books)
    _run(books, "2026-10-15")
    owed = _journal(books, "2026-10-01", "6110", "2120", "700.00")
    paid = _pay(books, "2026-10-16", ("2120", "750.00"))
    with books[0].connect() as conn:
        ctx = company_ctx(conn)
        ids = {a["number"]: a["id"] for a in shared.load_all_accounts(ctx)}
        posting = {r.voucher_id: r.id for r in conn.execute(select(m.posting.c.id, m.posting.c.voucher_id).where(
            m.posting.c.voucher_id.in_([owed, paid])))}

    def row(kind, owed_id, status="linked"):
        return {"id": new_id(), "company_id": ctx.company_id, "posting_id": posting[paid], "owed_posting_id": owed_id,
                "kind": kind, "account_id": ids["2120"], "amount": "1.00", "status": status, "operation_key": new_id(),
                "created_at": now()}

    for kind, owed_id in (("over", None), ("journal", posting[owed])):
        with books[0].begin() as conn:
            conn.execute(insert(pt.wage_payment).values(row(kind, owed_id)))
            conn.execute(insert(pt.wage_payment).values(row(kind, owed_id, "taken_back")))  # the record stays
        with pytest.raises(IntegrityError), books[0].begin() as conn:
            conn.execute(insert(pt.wage_payment).values(row(kind, owed_id)))
    with pytest.raises(IntegrityError), books[0].begin() as conn:  # more than owed names no owed posting
        conn.execute(insert(pt.wage_payment).values(row("over", posting[owed])))
