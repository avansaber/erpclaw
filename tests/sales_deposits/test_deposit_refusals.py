"""What a deposit refuses, and what refuses a deposit.

A deposit needs an open quote and a liability account, and the deposits stay below the quote's total. A deposit
invoice takes no discount or write-off (a credit note gives it back as a whole), a final that nets one cannot be a
draft, and a deposit that is held lets its quote convert after the validity date. Fresh made-up books, through the door.
"""
from __future__ import annotations

from erpclaw_core import models as m
from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import (D, QUOTE, TODAY, act, balance, convert, deposit, deposit_rows, estimate, invoice,
                           invoice_lines, pay, play, quote, refused, rows)

DEPOSIT_INVOICE_TEXT = "INV-2026-00001 is a deposit on EST-2026-00001. Credit it to give it back."


# 9. an ordered quote and a lost quote take no deposit, with the conversion's codes
def test_a_deposit_needs_an_open_quote(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    convert(eng, owner, monkeypatch)
    no = refused(eng, owner, "request_deposit",
                 {"estimate": QUOTE, "percent": "10", "account": "2160"}, "2026-11-21", monkeypatch)
    assert no["code"] == "estimate_ordered", no
    assert no["text"] == "Already converted to INV-2026-00002.", no

    lost = quote(eng, owner, monkeypatch, day="2026-11-21")
    assert lost == "EST-2026-00002"
    play(eng, owner, "change_estimate", {"estimate": lost, "status": "lost"}, "2026-11-21", monkeypatch)
    no = refused(eng, owner, "request_deposit",
                 {"estimate": lost, "percent": "10", "account": "2160"}, "2026-11-21", monkeypatch)
    assert no["code"] == "estimate_lost", no
    assert no["text"] == "Cannot convert a Lost quote.", no
    assert len(deposit_rows(eng)) == 1


# 10. the deposits with their tax stay below the quote total; a lowered quote refuses the conversion
def test_deposits_stay_below_the_quote_total(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    posted = deposit(eng, owner, monkeypatch, percent="60")
    assert posted["data"]["total"] == "1200.00", posted["data"]
    no = refused(eng, owner, "request_deposit",
                 {"estimate": QUOTE, "amount": "800.00", "account": "2160"}, TODAY, monkeypatch)
    assert no["code"] == "deposit_too_large", no
    assert len(deposit_rows(eng)) == 1
    assert balance(eng, "2160") == D("-1200.00")

    play(eng, owner, "change_estimate",
         {"estimate": QUOTE, "items": [{"item": "refit", "quantity": "1", "rate": "1000.00"}]},
         TODAY, monkeypatch)
    no = refused(eng, owner, "convert_estimate", {"estimate": QUOTE}, "2026-11-20", monkeypatch)
    assert no["code"] == "deposits_exceed_total", no
    assert estimate(eng)["status"] == "open"


# 11. the account of customer deposits is the default when left out, and the card names it; with none, the
# account is asked for. Only a liability with no role is taken
def test_the_deposit_account_is_a_liability(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert ("Account", "2160 Customer Deposits") in rows(card), card
    assert [f["field"] for f in card["filled_in"] if f["why"] == "default_account"] == ["account"], card
    with eng.begin() as conn:  # no account of customer deposits: the accounts are the choices
        conn.execute(m.account.update().where(m.account.c.number == "2160").values(name="Other Holding"))
    no = refused(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert no["code"] == "deposit_account_needed", no
    choices = [choice["label"] for choice in no["choices"]]
    assert "2160 Other Holding" in choices, no
    assert "2100 Accounts Payable" not in choices, no  # a liability with a role holds no deposit

    no = refused(eng, owner, "request_deposit",
                 {"estimate": QUOTE, "percent": "20", "account": "4100"}, TODAY, monkeypatch)
    assert no["code"] == "account_not_liability", no
    assert no["text"] == "4100 Sales is not a usable liability account.", no
    assert deposit_rows(eng) == []


# 11b. one usable liability account that is not the account of customer deposits is not taken for the money: the
# deposit asks, as on books with the short chart whose only such account is an asset receipt clearing account
def test_one_other_liability_account_is_not_a_default(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    with eng.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == "2160").values(name="Other Holding"))
        conn.execute(m.account.update().where(
            m.account.c.root_type == "liability", m.account.c.is_group.is_(False),
            m.account.c.account_type.is_(None), m.account.c.number != "2160").values(frozen=True))
    no = refused(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert no["code"] == "deposit_account_needed", no
    assert [choice["label"] for choice in no["choices"]] == ["2160 Other Holding"], no
    assert deposit_rows(eng) == []


# 12. a deposit invoice takes no discount and no write-off; the credit note that the words name is a card
def test_a_deposit_takes_no_discount_or_write_off(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    no = refused(eng, owner, "apply_invoice_discount",
                 {"invoice": "INV-2026-00001", "percent": 10}, TODAY, monkeypatch)
    assert (no["code"], no["text"]) == ("deposit_invoice", DEPOSIT_INVOICE_TEXT), no
    no = refused(eng, owner, "write_off_invoice", {"invoice": "INV-2026-00001"}, TODAY, monkeypatch)
    assert (no["code"], no["text"]) == ("deposit_invoice", DEPOSIT_INVOICE_TEXT), no
    card = act(eng, owner, "create_credit_note", {"invoice": "INV-2026-00001", "everything": True}, TODAY,
               monkeypatch)
    assert ("Deposit", "Deposit INV-2026-00001, 400.00, back from 2160 Customer Deposits. EST-2026-00001 will not "
                       "take it off any more.") in rows(card), rows(card)
    held = invoice(eng, "INV-2026-00001")
    assert (held["outstanding"], held["status"]) == (D("400.00"), "submitted")


# 13. while a deposit stands, the final is never a draft
def test_a_quote_with_a_deposit_converts_only_submitted(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    no = refused(eng, owner, "convert_estimate", {"estimate": QUOTE, "submit": False}, "2026-11-20", monkeypatch)
    assert no["code"] == "deposit_needs_submit", no
    assert estimate(eng)["status"] == "open"


# 14. a held deposit lets its quote convert after the validity date; a quote with none is still refused
def test_a_held_deposit_lets_an_expired_quote_convert(books, monkeypatch):
    eng, owner = books
    assert quote(eng, owner, monkeypatch, valid_days=1) == QUOTE
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00")
    other = quote(eng, owner, monkeypatch, valid_days=1)
    assert other == "EST-2026-00002"

    _card, posted = convert(eng, owner, monkeypatch, day="2026-11-20")
    assert posted["data"] == {"number": "INV-2026-00002", "total": "1600.00"}
    final = invoice(eng, "INV-2026-00002")
    _goods, less = invoice_lines(eng, final["id"])
    assert (less["amount"], less["deposit_invoice_id"]) == (D("-400.00"), invoice(eng, "INV-2026-00001")["id"])
    est = estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", final["id"])
    assert balance(eng, "2160") == D("0.00")

    no = refused(eng, owner, "convert_estimate", {"estimate": other}, "2026-11-20", monkeypatch)
    assert (no["code"], no["text"]) == ("estimate_expired", "Validity period of this quote has ended."), no
    no = refused(eng, owner, "request_deposit",
                 {"estimate": other, "percent": "20", "account": "2160"}, "2026-11-20", monkeypatch)
    assert no["code"] == "estimate_expired", no
