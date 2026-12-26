"""The whole move, then its proof and its sign-off."""
from __future__ import annotations

from erpclaw_core import door
from movein_flow import (BALANCES_MAP, BILL_ROWS, BILLS_CSV, BILLS_MAP, CUSTOMER_ROWS,
                         CUSTOMERS_CSV, CUSTOMERS_MAP, INVOICE_ROWS, INVOICES_CSV,
                         INVOICES_MAP, ITEM_ROWS, ITEMS_CSV, ITEMS_MAP, STOCK_CSV,
                         STOCK_MAP, STOCK_ROWS, SUPPLIER_ROWS, SUPPLIERS_CSV,
                         SUPPLIERS_MAP, TB_CSV, add_parties, books_amounts,
                         card_amounts, move_books, post_open_items, post_opening,
                         record_balances, record_batch, verify)

assert move_books is not None  # the shared books fixture, used by every test below


def amt(what: str, of, value: str) -> dict:
    return {"what": what, "of": of, "value": value, "currency": "USD"}


BEFORE_ACCOUNTS = [
    {"account": "1100", "source": "20000.00", "books": "20000.00", "diff": "0.00"},
    {"account": "1200", "source": "2450.50", "books": "2450.50", "diff": "0.00"},
    {"account": "1300", "source": "1500.00", "books": "1500.00", "diff": "0.00"},
    {"account": "2100", "source": "-1080.75", "books": "-1080.75", "diff": "0.00"},
    {"account": "3900", "source": "-22869.75", "books": "-20000.00", "diff": "2869.75"},
]
AFTER_ACCOUNTS = [
    {**row, "books": "-22869.75", "diff": "0.00"} if row["account"] == "3900" else row
    for row in BEFORE_ACCOUNTS]


def base_amounts(clearing: str) -> list:
    return [amt("source_debit", None, "23950.50"), amt("source_credit", None, "23950.50"),
            amt("books_debit", None, "23950.50"), amt("books_credit", None, "23950.50"),
            amt("source_net_debit", None, "23950.50"), amt("source_net_credit", None, "23950.50"),
            amt("clearing", "1910", clearing), amt("open_invoices", None, "2450.50"),
            amt("receivables", None, "2450.50"), amt("open_bills", None, "1080.75"),
            amt("payables", None, "1080.75"), amt("stock_source", None, "1500.00"),
            amt("stock_books", None, "1500.00")]


def account_amounts(accounts: list) -> list:
    out = []
    for row in accounts:
        out.append(amt("source", row["account"], row["source"]))
        out.append(amt("books", row["account"], row["books"]))
    return out


def move_all_in(eng, owner):
    assert record_batch(eng, "customers", "customers.csv", CUSTOMERS_CSV,
                        CUSTOMERS_MAP, CUSTOMER_ROWS, owner["name"]) == 1
    assert record_batch(eng, "suppliers", "suppliers.csv", SUPPLIERS_CSV,
                        SUPPLIERS_MAP, SUPPLIER_ROWS, owner["name"]) == 2
    assert record_batch(eng, "items", "items.csv", ITEMS_CSV, ITEMS_MAP,
                        ITEM_ROWS, owner["name"]) == 3
    assert record_batch(eng, "open_invoices", "invoices.csv", INVOICES_CSV,
                        INVOICES_MAP, INVOICE_ROWS, owner["name"], total="2450.50") == 4
    assert record_batch(eng, "open_bills", "bills.csv", BILLS_CSV, BILLS_MAP,
                        BILL_ROWS, owner["name"], total="1080.75") == 5
    assert record_batch(eng, "stock", "stock.csv", STOCK_CSV, STOCK_MAP,
                        STOCK_ROWS, owner["name"], total="1500.00") == 6
    assert record_balances(eng, "trial-balance.csv", TB_CSV, [
        ("1100", "20000.00", None, "posted"),
        ("1200", "2450.50", None, "check"),
        ("1300", "1500.00", None, "check"),
        ("2100", None, "1080.75", "check"),
        ("3900", None, "22869.75", "posted")],
        owner["name"], column_map=BALANCES_MAP,
        debit="23950.50", credit="23950.50", plug="-2869.75") == 7
    add_parties(eng, owner)
    post_open_items(eng,
                    [("Acme Corporation", "1200.00", "QB-101"),
                     ("Hooli", "450.00", "QB-102"),
                     ("Acme Corporation", "800.50", "QB-103")],
                    [("Initech Supply", "860.00", "B-771"),
                     ("Pied Piper Parts", "220.75", "B-772")])
    post_opening(eng, "OB-MOVE", [
        ("1100", "20000.00", "0"), ("1300", "1500.00", "0"),
        ("3900", "0", "20000.00"), ("1910", "0", "1500.00")])


def test_proof_before_sign_off_lists_every_figure(move_books):
    eng, owner = move_books
    move_all_in(eng, owner)
    read = verify(eng, owner)
    assert read["data"] == {
        "batches": 7, "source_debit": "23950.50", "source_credit": "23950.50",
        "books_debit": "23950.50", "books_credit": "23950.50", "clearing": "-2869.75",
        "open_invoices": "2450.50", "receivables": "2450.50", "open_bills": "1080.75",
        "payables": "1080.75", "stock_source": "1500.00", "stock_books": "1500.00",
        "source_net_debit": "23950.50", "source_net_credit": "23950.50", "equity_by_hand": "0.00",
        "undone_invoices": "0.00", "undone_bills": "0.00",
        "matches": False, "ready": True, "accounts": BEFORE_ACCOUNTS}
    assert read["amounts"] == [
        amt("clearing", "1910", "2869.75"), amt("open_invoices", None, "2450.50"),
        amt("stock_books", None, "1500.00"), amt("open_bills", None, "1080.75"),
    ] + base_amounts("-2869.75") + account_amounts(BEFORE_ACCOUNTS)
    assert read["source"] is None
    assert read["text"] == (
        "Everything matches. 1910 Temporary Opening holds 2,869.75, and the sign-off clears it. "
        "That is open invoices of 2,450.50 plus stock of 1,500.00 less open bills of 1,080.75. "
        "The source file totals 23,950.50 debit and 23,950.50 credit; "
        "the books total 23,950.50 debit and 23,950.50 credit. "
        "With the sales and costs of the file in 3900, the file totals 23,950.50 debit and 23,950.50 credit. "
        "1910 Temporary Opening is at -2,869.75. "
        "Open invoices total 2,450.50 against receivables of 2,450.50; "
        "open bills total 1,080.75 against payables of 1,080.75. "
        "The stock rows total 1,500.00 against stock of 1,500.00. "
        "1100 Bank: source 20,000.00, books 20,000.00. "
        "1200 Accounts Receivable: source 2,450.50, books 2,450.50. "
        "1300 Inventory: source 1,500.00, books 1,500.00. "
        "2100 Accounts Payable: source -1,080.75, books -1,080.75. "
        "3900 Opening Balance Equity: source -22,869.75, books -20,000.00. "
        "This counts the entries of the move only: opening, opening stock, old open items "
        "and sign-off. Other entries do not change it.")


def test_sign_off_posts_the_clearing_journal_and_proof_turns_true(move_books):
    eng, owner = move_books
    move_all_in(eng, owner)
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert card_amounts(card, "Clearing") == ["-2869.75"]
    assert books_amounts(card) == ["2869.75", "2869.75"]
    assert card["warnings"] == []
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "JE-2026-00001", "moved": "-2869.75"}
    assert posted["text"] == ("Signed off the move: JE-2026-00001 moved 2,869.75 USD from "
                              "1910 Temporary Opening into 3900 Opening Balance Equity.")
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert entry["voucher_type"] == "journal"
    assert entry["date"] == "2026-01-01"
    assert entry["lines"] == [
        {"account": "1910", "name": "Temporary Opening", "side": "debit",
         "amount": "2869.75", "party": None},
        {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
         "amount": "2869.75", "party": None}]
    read = verify(eng, owner)
    assert read["data"] == {
        "batches": 7, "source_debit": "23950.50", "source_credit": "23950.50",
        "books_debit": "23950.50", "books_credit": "23950.50", "clearing": "0.00",
        "open_invoices": "2450.50", "receivables": "2450.50", "open_bills": "1080.75",
        "payables": "1080.75", "stock_source": "1500.00", "stock_books": "1500.00",
        "source_net_debit": "23950.50", "source_net_credit": "23950.50", "equity_by_hand": "0.00",
        "undone_invoices": "0.00", "undone_bills": "0.00",
        "matches": True, "ready": True, "accounts": AFTER_ACCOUNTS}
    assert read["amounts"] == base_amounts("0.00") + account_amounts(AFTER_ACCOUNTS)
    assert read["text"] == (
        "The balance of each account equals the source's, the open items equal the receivable "
        "and the payable, the stock equals the stock rows, and 1910 Temporary Opening is at 0.00. "
        "The source file totals 23,950.50 debit and 23,950.50 credit; "
        "the books total 23,950.50 debit and 23,950.50 credit. "
        "With the sales and costs of the file in 3900, the file totals 23,950.50 debit and 23,950.50 credit. "
        "1910 Temporary Opening is at 0.00. "
        "Open invoices total 2,450.50 against receivables of 2,450.50; "
        "open bills total 1,080.75 against payables of 1,080.75. "
        "The stock rows total 1,500.00 against stock of 1,500.00. "
        "1100 Bank: source 20,000.00, books 20,000.00. "
        "1200 Accounts Receivable: source 2,450.50, books 2,450.50. "
        "1300 Inventory: source 1,500.00, books 1,500.00. "
        "2100 Accounts Payable: source -1,080.75, books -1,080.75. "
        "3900 Opening Balance Equity: source -22,869.75, books -22,869.75. "
        "This counts the entries of the move only: opening, opening stock, old open items "
        "and sign-off. Other entries do not change it.")


def test_second_sign_off_is_refused(move_books):
    eng, owner = move_books
    move_all_in(eng, owner)
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    again = door.act(eng, "movein_sign_off", {}, owner)
    assert again["kind"] == "refusal", again
    assert again["code"] == "movein_signed_off"
    assert again["text"] == "This move was signed off on 15 Feb 2026 (JE-2026-00001)."
