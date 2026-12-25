"""The check of the move counts the postings of the move itself, by their kind, with their undos."""
from __future__ import annotations

from datetime import date

import pytest
from conftest import drop_everything
from erpclaw_core import door
from move_day_flow import held_on, make_books, pay, post_ordinary, undo_posting
from movein_flow import (BALANCES_MAP_LOWER, BILLS_MAP, INVOICE_ROWS, INVOICES_CSV, INVOICES_MAP, add_parties,
                         record_balances, record_batch, verify)

START = date(2026, 10, 1)
BALANCES_CSV = "account,debit,credit\n1100,1000.00,\n1200,600.00,\n3900,,1600.00\n"
BALANCES_ROWS = [("1100", "1000.00", None, "posted"), ("1200", "600.00", None, "check"),
                 ("3900", None, "1600.00", "posted")]
INCOME_CSV = "account,debit,credit\n1100,12000.00,\n4100,,3000.00\n6100,1000.00,\n3900,,10000.00\n"
INCOME_ROWS = [("1100", "12000.00", None, "posted"), ("4100", None, "3000.00", "equity"),
               ("6100", "1000.00", None, "equity"), ("3900", None, "10000.00", "posted")]


@pytest.fixture
def books(monkeypatch):
    eng, owner = make_books(monkeypatch, START.isoformat())
    try:
        add_parties(eng, owner)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _opening(eng, bank: str, equity: str | None = None) -> None:
    post_ordinary(eng, START, "opening", [("1100", bank, "0"), ("3900", "0", equity or bank)])


def _old_invoice(eng, amount: str, day: date = START) -> str:
    return post_ordinary(eng, day, "sales_invoice", [("1200", amount, "0"), ("1910", "0", amount)],
                         party="Acme Corporation")


def _invoices_file(eng, owner, total: str, name: str = "invoices.csv") -> None:
    text = INVOICES_CSV + f"Acme Corporation,{name},2025-12-18,2026-01-17,1.00\n"  # each file has its own bytes
    record_batch(eng, "open_invoices", name, text, INVOICES_MAP, INVOICE_ROWS, owner["name"], total=total)


def _file_move(eng, owner, invoice: str = "600.00") -> str:
    """Balances (bank 1,000.00, receivables 600.00, equity 1,600.00) and one old invoice, not yet signed off."""
    record_balances(eng, "tb.csv", BALANCES_CSV, BALANCES_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1600.00", credit="1600.00", plug="-600.00")
    _opening(eng, "1000.00")
    _invoices_file(eng, owner, invoice)
    return _old_invoice(eng, invoice)


def _sign_off(eng, owner) -> None:
    pay(eng, owner, "movein_sign_off", {})


def _sale(eng, day: date = START) -> None:
    """A sale of the business, which may fall on the first day: no line on the clearing account."""
    post_ordinary(eng, day, "sales_invoice", [("1200", "100.00", "0"), ("4100", "0", "100.00")],
                  party="Acme Corporation")
    post_ordinary(eng, day, "sales_payment", [("1100", "70.00", "0"), ("1200", "0", "70.00")],
                  party="Acme Corporation")


def test_a_file_with_sales_and_costs_matches(books):
    eng, owner = books
    record_balances(eng, "tb.csv", INCOME_CSV, INCOME_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="13000.00", credit="13000.00",
                    plug="0.00", income_to_equity=True)
    _opening(eng, "12000.00")
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert read["data"]["source_debit"] == read["data"]["source_credit"] == "13000.00"
    assert read["data"]["source_net_debit"] == read["data"]["source_net_credit"] == "12000.00"
    assert ("With the sales and costs of the file in 3900, the file totals 12,000.00 debit and "
            "12,000.00 credit.") in read["text"]


@pytest.mark.parametrize("before_sign_off", [True, False])
def test_a_sale_on_the_first_day_does_not_change_the_answer(books, before_sign_off):
    eng, owner = books
    _file_move(eng, owner)
    if before_sign_off:
        _sale(eng)
    _sign_off(eng, owner)
    if not before_sign_off:
        _sale(eng)
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("600.00", "600.00")
    assert (read["data"]["books_debit"], read["data"]["books_credit"]) == ("1600.00", "1600.00")
    assert read["data"]["clearing"] == "0.00"
    assert [(a["account"], a["books"]) for a in read["data"]["accounts"]] == [
        ("1100", "1000.00"), ("1200", "600.00"), ("3900", "-1600.00")]


def test_one_open_item_too_few_says_no_and_typed_after_the_sign_off_says_yes(books):
    eng, owner = books
    record_balances(eng, "tb.csv", BALANCES_CSV, BALANCES_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1600.00", credit="1600.00", plug="-600.00")
    _opening(eng, "1000.00")
    _sign_off(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["matches"] is False
    assert "1200 Accounts Receivable differs from the source." in read["text"]
    pay(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("600.00", "600.00")


def test_an_old_invoice_undone_and_made_again_before_the_sign_off_leaves_nothing_on_1910(books):
    eng, owner = books
    record_balances(eng, "tb.csv", BALANCES_CSV, BALANCES_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1600.00", credit="1600.00", plug="-600.00")
    _opening(eng, "1000.00")
    _invoices_file(eng, owner, "500.00", "first.csv")
    undo_posting(eng, _old_invoice(eng, "500.00"), date(2026, 10, 3))
    _invoices_file(eng, owner, "600.00", "second.csv")
    _old_invoice(eng, "600.00", date(2026, 10, 3))
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert [row["amounts"] for row in card["rows"] if row["label"] == "Clearing"] == [["-600.00"]]
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["data"]["moved"] == "-600.00", done
    assert held_on(eng, "1910") == 0
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert read["data"]["clearing"] == "0.00"
    assert read["data"]["undone_invoices"] == "500.00"
    assert ("Open invoices total 1,100.00, less 500.00 undone, against receivables of 600.00"
            in read["text"])


def test_an_old_invoice_undone_after_the_sign_off_says_no(books):
    eng, owner = books
    invoice = _file_move(eng, owner)
    _sign_off(eng, owner)
    assert verify(eng, owner)["data"]["matches"] is True
    undo_posting(eng, invoice, date(2026, 12, 10))
    read = verify(eng, owner)
    assert read["data"]["matches"] is False
    assert read["data"]["clearing"] == "600.00"
    assert "1910 Temporary Opening is not at zero." in read["text"]
    assert "1200 Accounts Receivable differs from the source." in read["text"]


def test_an_entry_by_hand_on_3900_is_named_and_does_not_change_the_answer(books):
    eng, owner = books
    _file_move(eng, owner)
    _sign_off(eng, owner)
    post_ordinary(eng, START, "journal", [("1100", "5.00", "0"), ("3900", "0", "5.00")])
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert read["data"]["equity_by_hand"] == "5.00"
    assert ("3900 Opening Balance Equity also holds 5.00 credit from entries by hand; "
            "they are not part of the move.") in read["text"]
    assert any(a["what"] == "equity_by_hand" and a["value"] == "5.00" for a in read["amounts"])


def test_an_old_invoice_typed_after_a_move_by_file_goes_in_and_the_check_stays_right(books):
    eng, owner = books
    record_balances(eng, "tb.csv", "account,debit,credit\n1100,1000.00,\n1200,900.00,\n3900,,1900.00\n",
                    [("1100", "1000.00", None, "posted"), ("1200", "900.00", None, "check"),
                     ("3900", None, "1900.00", "posted")], owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1900.00", credit="1900.00", plug="-900.00")
    _opening(eng, "1000.00")
    _invoices_file(eng, owner, "600.00")
    _old_invoice(eng, "600.00")
    _sign_off(eng, owner)
    assert verify(eng, owner)["data"]["matches"] is False  # a forgotten invoice of 300.00
    card = door.act(eng, "record_opening_position", {
        "customer_lines": [{"customer": "Hooli", "amount": "300.00"}]}, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("900.00", "900.00")


BALANCES_900 = "account,debit,credit\n1100,1000.00,\n1200,900.00,\n3900,,1900.00\n"
BALANCES_900_ROWS = [("1100", "1000.00", None, "posted"), ("1200", "900.00", None, "check"),
                     ("3900", None, "1900.00", "posted")]


def _typed_bank_and_invoices_file_signed_off(eng, owner) -> None:
    """Bank typed on the opening card, one old invoice by file, then the sign-off."""
    record_balances(eng, "tb.csv", BALANCES_900, BALANCES_900_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1900.00", credit="1900.00", plug="-900.00")
    pay(eng, owner, "record_opening_position", {"bank_lines": [{"amount": "1000.00"}]})
    _invoices_file(eng, owner, "600.00")
    _old_invoice(eng, "600.00")
    _sign_off(eng, owner)
    assert verify(eng, owner)["data"]["matches"] is False  # forgotten invoices of 300.00 are missing


def test_an_old_invoice_typed_after_a_typed_bank_and_an_invoices_file_goes_in(books):
    eng, owner = books
    _typed_bank_and_invoices_file_signed_off(eng, owner)
    pay(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": "Hooli", "amount": "300.00"}]})
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("900.00", "900.00")
    assert read["data"]["clearing"] == "0.00"


def test_a_second_typed_old_invoice_goes_in_and_the_check_stays_right_after_each(books):
    eng, owner = books
    _typed_bank_and_invoices_file_signed_off(eng, owner)
    pay(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": "Hooli", "amount": "200.00", "old_reference": "OLD-7"}]})
    read = verify(eng, owner)
    assert read["data"]["matches"] is False  # 100.00 still missing, and the check says so
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("800.00", "800.00")
    pay(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": "Acme Corporation", "amount": "100.00"}]})
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_invoices"], read["data"]["receivables"]) == ("900.00", "900.00")
    assert read["data"]["clearing"] == "0.00"


def test_a_card_with_a_bank_line_is_still_refused_once_the_books_have_an_opening_position(books):
    eng, owner = books
    _typed_bank_and_invoices_file_signed_off(eng, owner)
    refused = door.act(eng, "record_opening_position", {"bank_lines": [{"amount": "50.00"}]}, owner)
    assert refused["kind"] != "card", refused
    assert "already have an opening position" in str(refused)


BILLS_CSV_ONE = ("supplier,old_number,original_date,due_date,open_amount\n"
                 "Initech Supply,B-771,2025-12-15,2026-01-14,200.00\n")
BILL_ROWS_ONE = [{"row_no": 2, "old_ref": "B-771", "local_kind": "bill", "label": "Initech Supply"}]
BALANCES_PAYABLE = "account,debit,credit\n1100,1000.00,\n2100,,300.00\n3900,,700.00\n"
BALANCES_PAYABLE_ROWS = [("1100", "1000.00", None, "posted"), ("2100", None, "300.00", "check"),
                         ("3900", None, "700.00", "posted")]


def _old_bill(eng, amount: str) -> str:
    return post_ordinary(eng, START, "supplier_bill", [("1910", amount, "0"), ("2100", "0", amount)],
                         party="Initech Supply")


def test_a_typed_old_bill_after_a_bills_file_and_the_sign_off_makes_the_check_right(books):
    eng, owner = books
    record_balances(eng, "tb.csv", BALANCES_PAYABLE, BALANCES_PAYABLE_ROWS, owner["name"],
                    column_map=BALANCES_MAP_LOWER, debit="1000.00", credit="1000.00", plug="0.00")
    pay(eng, owner, "record_opening_position", {"bank_lines": [{"amount": "1000.00"}]})
    text = BILLS_CSV_ONE
    record_batch(eng, "open_bills", "bills.csv", text, BILLS_MAP, BILL_ROWS_ONE, owner["name"], total="200.00")
    _old_bill(eng, "200.00")
    _sign_off(eng, owner)
    assert verify(eng, owner)["data"]["matches"] is False  # a forgotten bill of 100.00 is missing
    pay(eng, owner, "record_opening_position", {
        "supplier_lines": [{"supplier": "Initech Supply", "amount": "100.00"}]})
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert (read["data"]["open_bills"], read["data"]["payables"]) == ("300.00", "300.00")
    assert read["data"]["clearing"] == "0.00"
