"""Profit and loss on a cash basis when the books hold an imported pay run.

The cash basis cannot show wages: no figure is shown while a pay run stands, whatever the period, nor for a period
that holds a line of a pay run or of its reversal.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core import ledger
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.setup import create_company
from erpclaw_reports import cash_basis, shared
from tests.pos.scenarios import Counter
from tests.reports.test_profit_and_loss_cash_basis import (  # noqa: F401  (books is a fixture)
    NOV, OCT, TODAY, _bill, _leaves, _on, _pay_supplier, _pl, _report, books)

PROVIDER = "Acme Payroll"
CODES = [("GROSS", "6110"), ("NET", "2120")]
ADDS = [{"number": "6110", "name": "Salaries and Wages", "parent": "6000"},
        {"number": "2120", "name": "Accrued Payroll", "parent": "2000"}]
REFUSED = ("The books hold an imported pay run, and the cash basis cannot show its wages. Use the accrual basis. "
           "Nothing was changed.")
BEFORE_PAY_DATE = ("2026-10-01", "2026-10-14")


def _map(books):
    Counter(books[0]).enable("payroll_import")
    _on(books, "2026-10-01", "set_payroll_map", {
        "provider": PROVIDER, "add_accounts": ADDS,
        "rows": [{"code": code, "account": account} for code, account in CODES]})


def _run(books, day, run_id="R-1", amount="5000.00"):
    return _on(books, day, "import_pay_run", {
        "provider": PROVIDER, "run_id": run_id, "pay_date": day, "period_start": "2026-10-01",
        "period_end": "2026-10-15", "lines": [{"code": "GROSS", "debit": amount}, {"code": "NET", "credit": amount}]},
    )["data"]["number"]


def _reverse(books, number, day):
    _on(books, day, "reverse_pay_run", {"run": number, "reversal_date": day})


def _pay_wages(books, day, amount="5000.00"):
    """The bank debit for the run's net pay: no income or expense account is touched."""
    _on(books, day, "record_journal", {"date": day, "lines": [
        {"account": "2120", "debit": amount, "credit": None},
        {"account": "1100", "debit": None, "credit": amount}]})


def _rent(books, billed, paid):
    _bill(books, billed, "800.00")
    _pay_supplier(books, paid, "800.00")


def _assert_refused(books, window):
    refused = _report(books, window, "cash")
    assert (refused["kind"], refused["code"], refused["text"]) == ("refusal", "cash_basis_pay_run", REFUSED), refused
    assert not refused.get("data") and not refused.get("figures"), refused


def _assert_only_rent(books, window):
    res = _pl(books, window, "cash")
    assert res["data"]["expense_total"] == "800.00"
    assert list(_leaves(res).values()) == ["800.00"]


@pytest.mark.parametrize("window, accrual", [
    (NOV, {}),  # the run is before the period
    (OCT, {"6110": "5000.00"}),  # inside it
    (BEFORE_PAY_DATE, {}),  # after it
], ids=["run_before", "run_inside", "run_after"])
def test_a_standing_pay_run_refuses_every_period(books, window, accrual):
    _map(books)
    _run(books, "2026-10-15")
    _assert_refused(books, window)
    assert _leaves(_pl(books, window)) == accrual


@pytest.mark.parametrize("paid", ["2026-10-14", "2026-11-02"], ids=["before_pay_date", "after_pay_date"])
def test_the_day_the_wages_are_paid_is_refused(books, paid):
    _map(books)
    if paid < "2026-10-15":
        _pay_wages(books, paid)
        _run(books, "2026-10-15")
    else:
        _run(books, "2026-10-15")
        _pay_wages(books, paid)
    _assert_refused(books, (paid, paid))
    assert _leaves(_pl(books, (paid, paid))) == {}


def test_books_without_a_pay_run_are_unchanged(books):
    _map(books)
    _rent(books, "2026-10-05", "2026-10-06")
    _assert_only_rent(books, OCT)


def test_a_pay_run_reversed_before_the_period_does_not_block_it(books):
    _map(books)
    number = _run(books, "2026-10-15")
    _pay_wages(books, "2026-10-16")
    _reverse(books, number, "2026-10-31")
    _rent(books, "2026-11-03", "2026-11-04")
    _assert_only_rent(books, NOV)
    _assert_refused(books, OCT)


def test_a_period_with_a_line_of_a_reversed_run_is_refused(books):
    _map(books)
    number = _run(books, "2026-10-15")
    _reverse(books, number, "2026-11-10")
    _assert_refused(books, OCT)  # the run alone
    _assert_refused(books, NOV)  # the reversal alone: never minus 5000.00
    _assert_refused(books, (OCT[0], TODAY))
    assert _leaves(_pl(books, NOV)) == {"6110": "-5000.00"}
    # Neither line in the period and no run stands: the report answers.
    assert _leaves(_pl(books, ("2026-11-01", "2026-11-09"), "cash")) == {}


def test_one_standing_run_beside_a_reversed_one_still_refuses(books):
    _map(books)
    first = _run(books, "2026-10-15")
    _reverse(books, first, "2026-10-20")
    _run(books, "2026-10-31", run_id="R-2", amount="4900.00")
    _assert_refused(books, NOV)


@pytest.mark.postgres_only("more than one company in one books file")
def test_another_companys_pay_run_does_not_refuse_this_company(books):
    eng = books[0]
    _rent(books, "2026-10-05", "2026-10-06")
    other = create_company(eng, "Harbor Co")

    def october(conn, **company):
        ctx = company_ctx(conn, **company)
        accounts = shared.load_accounts(ctx, ["income", "expense"])
        found = cash_basis.cash_sums(ctx, accounts, date(2026, 10, 1), date(2026, 10, 31))
        return sorted(debit - credit for debit, credit in found.sums.values() if debit != credit)

    with eng.begin() as conn:
        ctx = company_ctx(conn, company_id=other)
        by_number = {a["number"]: a["id"] for a in shared.load_accounts(ctx, None)}
        ledger.post(ctx, date(2026, 10, 15), "payroll_run", "harbor-run", [
            ledger.Line(by_number["6300"], debit=Decimal("5000.00")),
            ledger.Line(by_number["1100"], credit=Decimal("5000.00"))])
    with eng.connect() as conn:
        assert october(conn, company_name="Cash Basis Co") == [Decimal("800.00")]
        with pytest.raises(Refusal) as caught:
            october(conn, company_id=other, company_name="Harbor Co")
        assert caught.value.code == "cash_basis_pay_run"
