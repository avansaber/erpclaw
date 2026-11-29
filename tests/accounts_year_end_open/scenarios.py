"""No-money scenario for open_fiscal_year: opening a fiscal year posts nothing.

It lives beside the year-end tests rather than in tests/accounts_year_end/scenarios.py, which belongs to the year-end close and is
outside what other suites may change; tests/test_moves_money.py reads every tests/*/scenarios.py."""


def open_fiscal_year(request, engine):
    return ({}, "Open the next financial year.")


NO_MONEY_SCENARIOS = {"open_fiscal_year": open_fiscal_year}
