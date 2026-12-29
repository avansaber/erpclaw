"""Without the list of all balances the move is not compared as a whole, before and after the sign-off."""
from __future__ import annotations

from erpclaw_core import door
from movein_flow import (BALANCES_MAP_LOWER, CUSTOMER_ROWS, CUSTOMERS_CSV, CUSTOMERS_MAP, ITEM_ROWS, ITEMS_CSV,
                         ITEMS_MAP, SUPPLIER_ROWS, SUPPLIERS_CSV, SUPPLIERS_MAP, move_books, record_balances,
                         record_batch, verify)
from test_verify_edges import record_masters_and_invoices

assert move_books is not None  # the shared books fixture

NOT_IN_YET = ("The list of all balances from the old books is not in yet, so the move cannot be compared as a "
              "whole. import_movein_balances brings it in.")
NO_LIST_WARNING = ("No list of all balances came in from the old books. These books take no such list after the "
                   "sign-off, so bring it in first if you have one.")
HOLDS = "1910 Temporary Opening holds 2,450.50, and the sign-off clears it."
MADE_OF = "That is open invoices of 2,450.50."


def _items_and_invoices(eng, owner) -> None:
    record_masters_and_invoices(eng, owner)
    assert record_batch(eng, "items", "items.csv", ITEMS_CSV, ITEMS_MAP, ITEM_ROWS, owner["name"]) == 3


def _list_ties(eng, owner) -> None:
    record_balances(eng, "balances-tb.csv", "account,debit,credit\n1200,2450.50,\n3900,,2450.50\n",
                    [("1200", "2450.50", None, "check"), ("3900", None, "2450.50", "posted")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="2450.50", credit="2450.50", plug="0.00")


def _sign_off(eng, owner) -> dict:
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card


def test_items_and_invoices_only_the_list_is_asked_for_before_and_after_the_sign_off(move_books):
    eng, owner = move_books
    _items_and_invoices(eng, owner)
    before = verify(eng, owner)
    assert before["data"]["matches"] is False and before["data"]["ready"] is False
    assert before["data"]["clearing"] == "-2450.50"
    assert before["data"]["source_debit"] is None and before["data"]["accounts"] == []
    assert before["text"].startswith(f"{NOT_IN_YET} {HOLDS} {MADE_OF} ")
    for gone in ("Everything matches", "with no balances file to compare", "The balance of each account equals",
                 "plus stock of 0.00", "less open bills of 0.00"):
        assert gone not in before["text"]
    assert "next_action" not in before["data"] and "next_action" not in before
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"][0] == NO_LIST_WARNING
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    after = verify(eng, owner)
    assert after["data"]["matches"] is False and after["data"]["clearing"] == "0.00"
    assert ("The open items equal the receivable and the payable, the stock equals the stock rows, and "
            "1910 Temporary Opening is at 0.00. No list of all balances was compared.") in after["text"]
    for gone in ("Everything matches", "with no balances file to compare", "The balance of each account equals",
                 NOT_IN_YET):
        assert gone not in after["text"]


def test_with_the_list_the_same_books_match_before_and_after_the_sign_off(move_books):
    eng, owner = move_books
    _items_and_invoices(eng, owner)
    _list_ties(eng, owner)
    before = verify(eng, owner)
    assert before["data"]["matches"] is True and before["data"]["ready"] is True
    assert before["text"].startswith(f"Everything matches. {HOLDS} {MADE_OF} ")
    assert NOT_IN_YET not in before["text"]
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == []
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    after = verify(eng, owner)
    assert after["data"]["matches"] is True and after["data"]["ready"] is True
    assert after["text"].startswith("The balance of each account equals the source's")
    assert "No list of all balances was compared." not in after["text"]


def test_the_list_that_comes_late_turns_the_check_true(move_books):
    eng, owner = move_books
    _items_and_invoices(eng, owner)
    assert verify(eng, owner)["data"]["matches"] is False
    _list_ties(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["matches"] is True and read["data"]["ready"] is True
    assert read["text"].startswith(f"Everything matches. {HOLDS} {MADE_OF} ")


def test_only_customers_and_suppliers_imported_say_the_first_sentence_only(move_books):
    eng, owner = move_books
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV, CUSTOMERS_MAP, CUSTOMER_ROWS,
                        owner["name"]) == 1
    assert record_batch(eng, "suppliers", "suppliers.csv", SUPPLIERS_CSV, SUPPLIERS_MAP, SUPPLIER_ROWS,
                        owner["name"]) == 2
    before = verify(eng, owner)
    assert before["data"]["matches"] is False and before["data"]["ready"] is False
    assert before["data"]["clearing"] == "0.00"
    assert before["text"].startswith(f"{NOT_IN_YET} The books total ")
    for gone in ("Everything matches", "That is", "holds", "with no balances file to compare"):
        assert gone not in before["text"]
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == [NO_LIST_WARNING]
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    after = verify(eng, owner)
    assert after["data"]["matches"] is False
    assert "No list of all balances was compared." in after["text"]
    assert "Everything matches" not in after["text"]


def test_the_open_items_that_do_not_tie_are_still_named_without_the_list(move_books):
    """Open invoices of the file with no receivable posted: the sentence of the failure comes after the first one."""
    eng, owner = move_books
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV, CUSTOMERS_MAP, CUSTOMER_ROWS,
                        owner["name"]) == 1
    from movein_flow import INVOICE_ROWS, INVOICES_CSV, INVOICES_MAP
    assert record_batch(eng, "open_invoices", "invoices.csv", INVOICES_CSV, INVOICES_MAP, INVOICE_ROWS,
                        owner["name"], total="2450.50") == 2
    read = verify(eng, owner)
    assert read["data"]["matches"] is False and read["data"]["ready"] is False
    assert read["text"].startswith(f"{NOT_IN_YET} The open invoices do not equal the receivables. ")


def test_the_no_list_warning_is_first_also_when_the_answer_about_the_earlier_books_is_yes(move_books):
    eng, owner = move_books
    _items_and_invoices(eng, owner)
    card = door.act(eng, "movein_sign_off", {"earlier_books": "yes", "income_account": "4100",
                                             "cost_account": "6100"}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"][0] == NO_LIST_WARNING
    assert card["warnings"].count(NO_LIST_WARNING) == 1
    assert len(card["warnings"]) > 1  # the warnings of the answer follow it
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
