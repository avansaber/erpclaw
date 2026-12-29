"""The proof's edges: later entries, missing files, folded rows, debit balances."""
from __future__ import annotations

import pytest
from sqlalchemy import update

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_move_in.sign_off import CONTRACT as SIGN_OFF
from movein_flow import (BALANCES_MAP_LOWER, BILL_ROWS, BILLS_CSV, BILLS_MAP,
                         CUSTOMER_ROWS, CUSTOMERS_CSV, CUSTOMERS_MAP, INVOICE_ROWS,
                         INVOICES_CSV, INVOICES_MAP, SUPPLIER_ROWS, SUPPLIERS_CSV,
                         SUPPLIERS_MAP, add_parties, books_amounts, card_amounts,
                         move_books, post_open_items, post_opening, record_balances,
                         record_batch, verify)

assert move_books is not None  # the shared books fixture, used by every test below

INCOME_TB_CSV = """account,debit,credit
1100,12000.00,
4100,,3000.00
6100,1000.00,
3900,,10000.00
"""


def record_masters_and_invoices(eng, owner):
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV,
                        CUSTOMERS_MAP, CUSTOMER_ROWS, owner["name"]) == 1
    assert record_batch(eng, "open_invoices", "invoices.csv", INVOICES_CSV,
                        INVOICES_MAP, INVOICE_ROWS, owner["name"], total="2450.50") == 2
    add_parties(eng, owner)
    post_open_items(eng,
                    [("Acme Corporation", "1200.00", "QB-101"),
                     ("Hooli", "450.00", "QB-102"),
                     ("Acme Corporation", "800.50", "QB-103")], [])


def record_masters_and_bills(eng, owner):
    assert record_batch(eng, "suppliers", "suppliers.csv", SUPPLIERS_CSV,
                        SUPPLIERS_MAP, SUPPLIER_ROWS, owner["name"]) == 1
    assert record_batch(eng, "open_bills", "bills.csv", BILLS_CSV, BILLS_MAP,
                        BILL_ROWS, owner["name"], total="1080.75") == 2
    add_parties(eng, owner)
    post_open_items(eng, [],
                    [("Initech Supply", "860.00", "B-771"),
                     ("Pied Piper Parts", "220.75", "B-772")])


def test_entry_after_the_move_leaves_the_proof_unchanged(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    before = verify(eng, owner)
    assert before["data"]["open_invoices"] == "2450.50"
    assert before["data"]["receivables"] == "2450.50"
    card = door.act(eng, "record_journal", {
        "date": "2026-02-10", "memo": "February rent",
        "lines": [{"account": "6100", "debit": "50.00", "credit": None},
                  {"account": "1100", "debit": None, "credit": "50.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    after = verify(eng, owner)
    assert after["data"] == before["data"]
    assert after["amounts"] == before["amounts"]
    assert after["text"] == before["text"]


def test_no_balances_batch_leaves_the_source_figures_null(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["batches"] == 2
    assert read["data"]["source_debit"] is None
    assert read["data"]["source_credit"] is None
    assert read["data"]["stock_source"] is None
    assert read["data"]["accounts"] == []
    assert read["data"]["clearing"] == "-2450.50"
    assert read["data"]["matches"] is False
    whats = {entry["what"] for entry in read["amounts"]}
    assert whats.isdisjoint({"source_debit", "source_credit", "stock_source"})
    assert read["data"]["ready"] is False
    assert read["text"].startswith(
        "The list of all balances from the old books is not in yet, so the move cannot be compared as a whole. "
        "import_movein_balances brings it in. "
        "1910 Temporary Opening holds 2,450.50, and the sign-off clears it. "
        "That is open invoices of 2,450.50. ")
    assert "Everything matches" not in read["text"] and "is not at zero" not in read["text"]
    assert "with no balances file to compare" not in read["text"]
    assert read["text"].endswith("This counts the entries of the move only: opening, opening stock, "
                                 "old open items and sign-off. Other entries do not change it.")


def test_masters_only_has_nothing_to_compare_with_no_balances_batch(move_books):
    eng, owner = move_books
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV,
                        CUSTOMERS_MAP, CUSTOMER_ROWS, owner["name"]) == 1
    read = verify(eng, owner)
    assert read["data"]["matches"] is False and read["data"]["ready"] is False
    assert read["data"]["clearing"] == "0.00"
    assert read["text"].startswith(
        "The list of all balances from the old books is not in yet, so the move cannot be compared as a whole. "
        "import_movein_balances brings it in. The books total ")
    assert "Everything matches" not in read["text"] and "That is" not in read["text"]


def test_income_rows_fold_into_the_equity_source_and_warn_on_the_card(move_books):
    eng, owner = move_books
    assert record_balances(eng, "income-tb.csv", INCOME_TB_CSV, [
        ("1100", "12000.00", None, "posted"),
        ("4100", None, "3000.00", "equity"),
        ("6100", "1000.00", None, "equity"),
        ("3900", None, "10000.00", "posted")],
        owner["name"], column_map=BALANCES_MAP_LOWER, debit="13000.00",
        credit="13000.00", plug="0.00", income_to_equity=True) == 1
    post_opening(eng, "OB-INCOME", [("1100", "12000.00", "0"), ("3900", "0", "12000.00")])
    read = verify(eng, owner)
    assert read["data"]["accounts"] == [
        {"account": "1100", "source": "12000.00", "books": "12000.00", "diff": "0.00"},
        {"account": "3900", "source": "-12000.00", "books": "-12000.00", "diff": "0.00"}]
    # The sales and costs of the file sit in 3900 in the books: net is compared with net.
    assert read["data"]["matches"] is True
    assert read["data"]["source_debit"] == read["data"]["source_credit"] == "13000.00"
    assert read["data"]["source_net_debit"] == read["data"]["source_net_credit"] == "12000.00"
    assert read["data"]["books_debit"] == read["data"]["books_credit"] == "12000.00"
    assert "The source totals do not equal the books totals." not in read["text"]
    assert ("With the sales and costs of the file in 3900, the file totals 12,000.00 debit "
            "and 12,000.00 credit.") in read["text"]
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card_amounts(card, "Clearing") == ["0.00"]
    assert books_amounts(card) == []
    assert card["warnings"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": None, "moved": "0.00"}


def test_debit_clearing_posts_the_opposite_journal(move_books):
    eng, owner = move_books
    record_masters_and_bills(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["clearing"] == "1080.75"
    assert read["data"]["matches"] is False
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card_amounts(card, "Clearing") == ["1080.75"]
    assert books_amounts(card) == ["1080.75", "1080.75"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["moved"] == "1080.75"
    assert len(posted["ledger"]) == 1
    assert posted["ledger"][0]["lines"] == [
        {"account": "1910", "name": "Temporary Opening", "side": "credit",
         "amount": "1080.75", "party": None},
        {"account": "3900", "name": "Opening Balance Equity", "side": "debit",
         "amount": "1080.75", "party": None}]
    read = verify(eng, owner)
    assert read["data"]["clearing"] == "0.00"
    assert read["data"]["matches"] is False  # no list of all balances was compared
    assert "No list of all balances was compared." in read["text"]


def _switch_journal_off(eng):
    with eng.begin() as conn:
        conn.execute(update(m.plugin_install).where(
            m.plugin_install.c.name == "journal").values(status="disabled"))


def test_sign_off_that_must_post_refuses_with_journal_off(move_books):
    eng, owner = move_books
    record_masters_and_bills(eng, owner)
    _switch_journal_off(eng)
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as raised:
            SIGN_OFF.preview(ctx, SIGN_OFF.input_model.model_validate({}))
    assert raised.value.code == "plugin_not_enabled"
    answered = door.act(eng, "movein_sign_off", {}, owner)
    assert answered["kind"] == "switch_on"


def test_zero_sign_off_records_with_journal_off(move_books):
    eng, owner = move_books
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV,
                        CUSTOMERS_MAP, CUSTOMER_ROWS, owner["name"]) == 1
    _switch_journal_off(eng)
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": None, "moved": "0.00"}
