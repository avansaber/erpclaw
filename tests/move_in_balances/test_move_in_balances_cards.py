"""The balances card and its posting: the full move file, a new chart account,
the income tick and the stock check row.
"""
from __future__ import annotations

import pytest

from tests.support.books import new_ledger_lines, picture

from balances_helpers import (approve, books_amounts, card_lines, finish, hold, line_figures,
                              make_books, propose, stored_batches)

FULL_MOVE = """Account,Debit,Credit
1100,20000.00,
1200,2450.50,
1300,1500.00,
2100,,1080.75
3900,,22869.75
"""

FULL_MAP = {"Account": "account", "Debit": "debit", "Credit": "credit"}

INCOME_FILE = """account,debit,credit
1100,12000.00,
4100,,3000.00
6100,1000.00,
3900,,10000.00
"""

INCOME_MAP = {"account": "account", "debit": "debit", "credit": "credit"}

STOCK_FILE = """account,debit,credit
1100,10000.00,
1300,660.00,
3900,,10660.00
"""

NEW_ACCOUNT_FILE = """Account,Debit,Credit
1500,5000.00,
3900,,5000.00
"""


@pytest.fixture
def books():
    engine = make_books()
    try:
        yield engine
    finally:
        finish(engine)


def _args(name, mapping, **extra):
    return {"file": name, "source": "spreadsheet", "column_map": mapping, **extra}


def test_full_move_posts_two_rows_and_a_plug(books):
    from erpclaw_core import door

    hold(books, "trial-balance.csv", FULL_MOVE)
    before = picture(books)
    outcome = propose(books, _args("trial-balance.csv", FULL_MAP))
    assert outcome.status == "card", outcome.text
    card = outcome.card
    figures = line_figures(card)
    assert figures["Total debit"] == ["23950.50"]
    assert figures["Total credit"] == ["23950.50"]
    assert figures["Equity plug"] == ["2869.75"]
    assert figures["Row 2"] == ["20000.00", "0.00"]
    assert figures["Row 3"] == ["2450.50", "0.00"]
    assert figures["Row 4"] == ["1500.00", "0.00"]
    assert figures["Row 5"] == ["0.00", "1080.75"]
    assert figures["Row 6"] == ["0.00", "22869.75"]
    assert books_amounts(card) == ["20000.00", "22869.75", "2869.75"]
    assert card.get("filled_in", []) == []
    assert card.get("needs", {}).get("amount") == "23950.50"
    lines = card_lines(card)
    assert "1100 Bank: posts" in lines["Row 2"]
    assert "1200 Accounts Receivable: check row, tied to the open invoices" in lines["Row 3"]
    assert "the balance of each account equals the source's" in lines["Tie"]
    assert "the check rows 1200, 1300 and 2100 net 2869.75" in lines["Equity plug"]
    posted = approve(books, outcome)
    assert posted.status == "committed", posted.text
    assert posted.text == ("Imported the opening balances of trial-balance.csv as batch 1: "
                           "OP-2026-00001; debits and credits 23,950.50 USD; "
                           "equity plug 2,869.75 USD.")
    assert posted.data["batch"] == 1
    assert posted.data["debit"] == "23950.50"
    assert posted.data["credit"] == "23950.50"
    assert posted.data["plug"] == "-2869.75"
    assert posted.data["number"] == "OP-2026-00001"
    shown = new_ledger_lines(before, picture(books))
    assert sorted((line["account"], line["side"], line["amount"]) for line in shown) == [
        ("1100", "debit", "20000.00"), ("3900", "credit", "22869.75"),
        ("3900", "debit", "2869.75")]
    kept, entries = stored_batches(books)[0]
    assert (kept["number"], kept["kind"], kept["file_name"]) == (1, "balances", "trial-balance.csv")
    assert (kept["debit"], kept["credit"], kept["plug"]) == ("23950.50", "23950.50", "-2869.75")
    assert kept["income_to_equity"] is False
    assert kept["voucher_number"] == "OP-2026-00001"
    assert [entry["row_role"] for entry in entries] == ["posted", "check", "check", "check",
                                                       "posted"]
    res = door.act(books, "get_report", {"report": "trial_balance",
                                         "period": {"kind": "from_to", "start": "2026-03-01",
                                                    "end": "2026-03-31"}}, door.person(books))
    assert res["kind"] == "read", res
    by = {row["number"]: row for row in res["data"]["rows"]}
    assert (by["1100"]["opening_debit"], by["1100"]["opening_credit"]) == ("20000.00", "0.00")
    assert (by["3900"]["opening_debit"], by["3900"]["opening_credit"]) == ("2869.75", "22869.75")
    assert "1200" not in by


def test_new_chart_account_posts_with_no_plug(books):
    from erpclaw_core.accounts import create_account
    from erpclaw_core.common import company_ctx

    with books.begin() as conn:
        create_account(company_ctx(conn), number="1500", name="Equipment", root="asset",
                       parent="1000", account_type=None)
    hold(books, "trial-balance.csv", NEW_ACCOUNT_FILE)
    before = picture(books)
    outcome = propose(books, _args("trial-balance.csv", FULL_MAP))
    assert outcome.status == "card", outcome.text
    figures = line_figures(outcome.card)
    assert figures["Total debit"] == ["5000.00"]
    assert figures["Total credit"] == ["5000.00"]
    assert figures["Equity plug"] == ["0.00"]
    assert books_amounts(outcome.card) == ["5000.00", "5000.00"]
    posted = approve(books, outcome)
    assert posted.status == "committed", posted.text
    assert posted.data["plug"] == "0.00"
    assert posted.data["batch"] == 1
    shown = new_ledger_lines(before, picture(books))
    assert sorted((line["account"], line["side"], line["amount"]) for line in shown) == [
        ("1500", "debit", "5000.00"), ("3900", "credit", "5000.00")]


def test_income_tick_moves_trading_rows_into_equity(books):
    hold(books, "income-tb.csv", INCOME_FILE)
    before = picture(books)
    outcome = propose(books, _args("income-tb.csv", INCOME_MAP, income_to_equity=True))
    assert outcome.status == "card", outcome.text
    figures = line_figures(outcome.card)
    assert figures["Total debit"] == ["13000.00"]
    assert figures["Total credit"] == ["13000.00"]
    assert figures["Equity plug"] == ["0.00"]
    assert figures["Row 2"] == ["12000.00", "0.00"]
    assert figures["Row 3"] == ["0.00", "3000.00"]
    assert figures["Row 4"] == ["1000.00", "0.00"]
    assert figures["Row 5"] == ["0.00", "10000.00"]
    assert books_amounts(outcome.card) == ["12000.00", "3000.00", "1000.00", "10000.00"]
    lines = card_lines(outcome.card)
    assert "4100 Sales: moves to 3900 Opening Balance Equity" in lines["Row 3"]
    posted = approve(books, outcome)
    assert posted.status == "committed", posted.text
    assert posted.data["plug"] == "0.00"
    kept, entries = stored_batches(books)[0]
    assert kept["income_to_equity"] is True
    assert [entry["row_role"] for entry in entries] == ["posted", "equity", "equity", "posted"]
    shown = new_ledger_lines(before, picture(books))
    assert sorted((line["account"], line["side"], line["amount"]) for line in shown) == [
        ("1100", "debit", "12000.00"), ("3900", "credit", "10000.00"),
        ("3900", "credit", "3000.00"), ("3900", "debit", "1000.00")]


def test_stock_check_row_plugs_against_the_bank(books):
    hold(books, "trial-balance.csv", STOCK_FILE)
    before = picture(books)
    outcome = propose(books, _args("trial-balance.csv", INCOME_MAP))
    assert outcome.status == "card", outcome.text
    figures = line_figures(outcome.card)
    assert figures["Total debit"] == ["10660.00"]
    assert figures["Total credit"] == ["10660.00"]
    assert figures["Equity plug"] == ["660.00"]
    assert books_amounts(outcome.card) == ["10000.00", "10660.00", "660.00"]
    lines = card_lines(outcome.card)
    assert "the check row 1300 nets 660.00" in lines["Equity plug"]
    posted = approve(books, outcome)
    assert posted.status == "committed", posted.text
    assert posted.data["plug"] == "-660.00"
    shown = new_ledger_lines(before, picture(books))
    assert sorted((line["account"], line["side"], line["amount"]) for line in shown) == [
        ("1100", "debit", "10000.00"), ("3900", "credit", "10660.00"),
        ("3900", "debit", "660.00")]


def test_check_rows_only_commit_with_no_voucher(books):
    hold(books, "checks.csv", "account,debit,credit\n1200,800.00,\n2100,,800.00\n")
    before = picture(books)
    outcome = propose(books, _args("checks.csv", INCOME_MAP))
    assert outcome.status == "card", outcome.text
    assert books_amounts(outcome.card) == []
    assert card_lines(outcome.card)["Posts"] == "No row posts: the 2 rows are check rows."
    posted = approve(books, outcome)
    assert posted.status == "committed", posted.text
    assert posted.data["number"] is None
    assert posted.data["plug"] == "0.00"
    assert "no voucher posted" in posted.text
    assert new_ledger_lines(before, picture(books)) == []
    assert len(stored_batches(books)) == 1
