"""A balances file on its own, then a sign-off with nothing to move."""
from __future__ import annotations

from erpclaw_core import door
from movein_flow import (BALANCES_MAP_LOWER, books_amounts, card_amounts, move_books,
                         post_opening, record_balances, verify)

assert move_books is not None  # the shared books fixture, used by every test below

BALANCES_ONLY_CSV = """account,debit,credit
1100,10000.00,
1300,660.00,
3900,,10660.00
"""


def test_balances_only_then_a_zero_sign_off(move_books):
    eng, owner = move_books
    assert record_balances(eng, "trial-balance.csv", BALANCES_ONLY_CSV, [
        ("1100", "10000.00", None, "posted"),
        ("1300", "660.00", None, "check"),
        ("3900", None, "10660.00", "posted")],
        owner["name"], column_map=BALANCES_MAP_LOWER, debit="10660.00",
        credit="10660.00", plug="-660.00") == 1
    post_opening(eng, "OB-MOVE", [
        ("1100", "10000.00", "0"), ("1300", "660.00", "0"), ("3900", "0", "10660.00")])

    expected_accounts = [
        {"account": "1100", "source": "10000.00", "books": "10000.00", "diff": "0.00"},
        {"account": "1300", "source": "660.00", "books": "660.00", "diff": "0.00"},
        {"account": "3900", "source": "-10660.00", "books": "-10660.00", "diff": "0.00"}]
    expected_data = {
        "batches": 1, "source_debit": "10660.00", "source_credit": "10660.00",
        "books_debit": "10660.00", "books_credit": "10660.00", "clearing": "0.00",
        "open_invoices": "0.00", "receivables": "0.00", "open_bills": "0.00",
        "payables": "0.00", "stock_source": "660.00", "stock_books": "660.00",
        "source_net_debit": "10660.00", "source_net_credit": "10660.00", "equity_by_hand": "0.00",
        "undone_invoices": "0.00", "undone_bills": "0.00",
        "matches": True, "ready": True, "accounts": expected_accounts}
    read = verify(eng, owner)
    assert read["data"] == expected_data
    assert read["text"].startswith(
        "The balance of each account equals the source's, the open items equal the receivable "
        "and the payable, the stock equals the stock rows, and 1910 Temporary Opening is at 0.00.")

    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card_amounts(card, "Clearing") == ["0.00"]
    assert books_amounts(card) == []
    assert card["books"] == []
    assert card["warnings"] == []
    posting = [row for row in card["rows"] if row["label"] == "Posting"]
    assert len(posting) == 1
    assert posting[0]["value"] == ("Nothing to move: 1910 Temporary Opening is at 0.00. "
                                   "Approving records the sign-off.")
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": None, "moved": "0.00"}
    assert posted["ledger"] == []

    again = verify(eng, owner)
    assert again["data"] == expected_data
