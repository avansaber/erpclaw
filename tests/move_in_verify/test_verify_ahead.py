"""The check before the sign-off says which failures the sign-off clears and which stay."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.plugins import REGISTRY
from movein_flow import (BALANCES_MAP_LOWER, START, _account_ids, move_books, record_balances, verify)
from test_verify_edges import record_masters_and_invoices

assert move_books is not None  # the shared books fixture

SIGNED_TEXT = "Everything matches. 1910 Temporary Opening holds 2,450.50, and the sign-off clears it."
NOT_IN_YET = ("The list of all balances from the old books is not in yet, so the move cannot be compared as a "
              "whole. import_movein_balances brings it in.")


def record_ties_file(eng, owner) -> None:
    """The list of all balances that the open invoices of record_masters_and_invoices tie to."""
    record_balances(eng, "balances-tb.csv", "account,debit,credit\n1200,2450.50,\n3900,,2450.50\n",
                    [("1200", "2450.50", None, "check"), ("3900", None, "2450.50", "posted")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="2450.50", credit="2450.50", plug="0.00")


def _journal_on_clearing(eng, amount: str) -> None:
    """Money put on 1910 by a journal, the way a prepayment lands there: it is not an open invoice."""
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, START, "journal", "TEST-JE-1", [
            ledger.Line(ids["1100"], debit=Decimal(amount)),
            ledger.Line(ids["1910"], credit=Decimal(amount))], memo="Money ahead from a customer")


def test_when_nothing_stays_the_check_says_everything_matches_and_what_1910_is_made_of(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    record_ties_file(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["matches"] is True and read["data"]["ready"] is True
    assert read["text"].startswith(SIGNED_TEXT + " That is open invoices of 2,450.50. ")
    assert "is not at zero" not in read["text"] and "do not equal" not in read["text"]
    # The new figures come first in the list, in the order of the text; the old ones stay, in their order.
    assert [(a["what"], a["value"]) for a in read["amounts"][:2]] == [
        ("clearing", "2450.50"), ("open_invoices", "2450.50")]
    assert [(a["what"], a["value"]) for a in read["amounts"][2:]][:1] == [("source_debit", "2450.50")]
    assert read["data"]["clearing"] == "-2450.50"


def test_the_answer_passes_check_answer_with_the_reads_contract(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    record_ties_file(eng, owner)
    from erpclaw_move_in.verify import MoveinVerify, run_verify

    with eng.connect() as conn:
        result = run_verify(company_ctx(conn), MoveinVerify())
    contract = REGISTRY.contracts["movein_verify"]
    shown = check_answer(contract, result)
    assert [a["what"] for a in shown[:3]] == ["clearing", "open_invoices", "source_debit"]


def test_money_on_1910_that_is_not_an_open_item_says_nothing_of_what_it_is_made_of(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    record_balances(eng, "balances-tb.csv", "account,debit,credit\n1100,100.00,\n1200,2450.50,\n3900,,2550.50\n",
                    [("1100", "100.00", None, "check"), ("1200", "2450.50", None, "check"),
                     ("3900", None, "2550.50", "posted")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="2550.50", credit="2550.50", plug="0.00")
    _journal_on_clearing(eng, "100.00")
    read = verify(eng, owner)
    assert read["data"]["clearing"] == "-2550.50"
    assert read["data"]["ready"] is True
    assert read["text"].startswith("Everything matches. 1910 Temporary Opening holds 2,550.50, and the sign-off "
                                   "clears it. The ")
    assert "That is open invoices" not in read["text"]
    assert [a["what"] for a in read["amounts"][:2]] == ["clearing", "source_debit"]


def test_the_failures_that_stay_come_first_and_the_clearing_is_told_after_them(move_books):
    """A bill by hand on an account of the file is not part of the move, so it stays after the sign-off."""
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    record_balances(eng, "balances-tb.csv", "account,debit,credit\n1200,2450.50,\n6100,318.75,\n",
                    [("1200", "2450.50", None, "check"), ("6100", "318.75", None, "check")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="2769.25", credit="0.00", plug="0.00")
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ledger.post(company_ctx(conn), START, "supplier_bill", "HAND-BILL-1", [
            ledger.Line(ids["6100"], debit=Decimal("318.75")),
            ledger.Line(ids["1100"], credit=Decimal("318.75"))], memo="A bill entered by hand")
    read = verify(eng, owner)
    assert read["data"]["matches"] is False and read["data"]["ready"] is False
    text = read["text"]
    assert text.startswith("The source totals do not equal the books totals. "
                           "6100 Rent differs from the source by 318.75: that is what you entered by hand. "
                           "The sign-off clears 1910 Temporary Opening, 2,450.50 now. ")
    assert "Everything matches" not in text and "is not at zero" not in text
    whats = [(a["what"], a["of"], a["value"]) for a in read["amounts"][:2]]
    assert whats == [("by_hand", "6100", "318.75"), ("clearing", "1910", "2450.50")]
    assert "Deliveries and bills that you entered by hand are not part of the move" in text


def test_after_the_sign_off_the_answer_is_the_one_of_before(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    record_ties_file(eng, owner)
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    read = verify(eng, owner)
    assert read["data"]["matches"] is True and read["data"]["ready"] is True
    assert read["text"].startswith("The balance of each account equals the source's")
