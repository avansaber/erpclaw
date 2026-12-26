"""A deposit on an open quote is an invoice of one account line, and the quote's final invoice takes it off.

The deposit posts the receivable against the liability account the owner names and leaves the quote open; the
conversion nets every deposit that stands, so the deposit account comes back to zero and one sale leaves one
receivable. With no deposit the conversion is as it always was. Fresh made-up books, through the door.
"""
from __future__ import annotations

from datetime import date

from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import (D, QUOTE, TODAY, account_id, act, approve, balance, by_account, convert, deposit,
                           deposit_rows, estimate, invoice, invoice_lines, pay, play, posting, quote, refused, rows)


# 1. the deposit: one account line on the liability, the quote left open
def test_a_deposit_is_one_account_line_and_the_quote_stays_open(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit",
               {"estimate": QUOTE, "percent": "20", "account": "2160"}, TODAY, monkeypatch)
    shown = rows(card)
    assert ("Quote", QUOTE) in shown, shown
    assert ("Customer", "Bright Dental") in shown, shown
    labels = [label for label, _value in shown if label != "Company"]
    assert labels == ["Quote", "Customer", "Deposit", "Total", "Account", "Due", "Quote stays open"], shown
    assert ("Total", "400.00 USD") in shown, shown
    assert ("Account", "2160 Customer Deposits") in shown, shown
    assert ("Due", "17 Dec 2026") in shown, shown
    assert ("Quote stays open", "EST-2026-00001 stays open; converting it takes this deposit off.") in shown, shown
    # the card's books are the posting: the receivable and the deposit account
    assert sorted(b["amount"] for b in card["books"]) == ["400.00", "400.00"], card["books"]

    posted = approve(eng, owner, card)
    assert posted["text"] == ("Requested a deposit on quote EST-2026-00001 for Bright Dental: "
                              "invoice INV-2026-00001, 400.00 USD, due 17 Dec 2026.")
    assert posted["data"] == {"number": "INV-2026-00001", "estimate": QUOTE, "total": "400.00"}

    inv = invoice(eng, "INV-2026-00001")
    assert (inv["total"], inv["outstanding"], inv["status"]) == (D("400.00"), D("400.00"), "submitted")
    assert (inv["posting_date"], inv["due_date"]) == (date(2026, 11, 17), date(2026, 12, 17))
    (line,) = invoice_lines(eng, inv["id"])
    assert line["item_id"] is None
    assert line["account_id"] == account_id(eng, "2160")
    assert (line["quantity"], line["amount"]) == (D("1"), D("400.00"))
    assert line["note"] == "Deposit on EST-2026-00001 (20%)"
    assert "EST-2026-00001" in line["note"]
    assert line["deposit_invoice_id"] is None
    assert posting(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", D("400.00"), "Bright Dental"),
        ("2160", "credit", D("400.00"), None)]

    est = estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("open", None)
    (row,) = deposit_rows(eng)
    assert (row["invoice_id"], row["estimate_id"]) == (inv["id"], est["id"])
    assert D(str(row["percent"])) == D("20")


# 2. the final invoice nets the paid deposit: one receivable, the deposit account back to zero
def test_the_final_invoice_takes_the_deposit_off(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    card, posted = convert(eng, owner, monkeypatch)
    shown = rows(card)
    assert ("Item", "1 x refit @ 2,000.00 = 2,000.00") in shown, shown
    assert ("Less deposit", "INV-2026-00001: -400.00") in shown, shown
    assert ("Total", "1,600.00 USD") in shown, shown
    # the card's books are the real posting: the receivable, the sale and the deposit account
    assert sorted(b["amount"] for b in card["books"]) == ["1600.00", "2000.00", "400.00"], card["books"]
    assert sorted(b["text"] for b in card["books"]) == ["Accounts Receivable (Bright Dental) +1,600.00",
                                                        "Customer Deposits (2160) -400.00",
                                                        "Sales +2,000.00"], card["books"]
    labels = [label for label, _value in shown]
    # the deposit comes off just before the tax row, which the card of a new invoice has too, and the total
    assert labels[labels.index("Less deposit"):labels.index("Total") + 1] == ["Less deposit", "Tax", "Total"], shown
    assert ("Tax", "No tax on any line.") in shown
    assert posted["data"] == {"number": "INV-2026-00002", "total": "1600.00"}
    assert posted["text"] == ("Converted quote EST-2026-00001 to invoice INV-2026-00002 "
                              "for Bright Dental: 1,600.00 USD, due 20 Dec 2026.")

    held = invoice(eng, "INV-2026-00001")
    final = invoice(eng, "INV-2026-00002")
    assert (final["total"], final["outstanding"], final["status"]) == (D("1600.00"), D("1600.00"), "submitted")
    goods, less = invoice_lines(eng, final["id"])
    assert goods["item_id"] is not None and goods["deposit_invoice_id"] is None
    assert (goods["quantity"], goods["rate"], goods["amount"]) == (D("1"), D("2000.00"), D("2000.00"))
    assert (less["item_id"], less["account_id"], less["amount"], less["note"], less["deposit_invoice_id"]) == (
        None, account_id(eng, "2160"), D("-400.00"), "Less deposit INV-2026-00001", held["id"])
    assert posting(eng, "sales_invoice", final["id"]) == [
        ("1200", "debit", D("1600.00"), "Bright Dental"),
        ("2160", "debit", D("400.00"), None),
        ("4100", "credit", D("2000.00"), None)]
    assert balance(eng, "2160") == D("0.00")

    est = estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", final["id"])


# 3. a cancelled deposit stands no more: the final is the whole quote
def test_a_cancelled_deposit_leaves_the_netting(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    play(eng, owner, "cancel_invoice", {"invoice": "INV-2026-00001"}, "2026-11-18", monkeypatch)
    assert invoice(eng, "INV-2026-00001")["status"] == "cancelled"
    card, posted = convert(eng, owner, monkeypatch)
    assert "Less deposit" not in [label for label, _value in rows(card)], rows(card)
    assert posted["data"] == {"number": "INV-2026-00002", "total": "2000.00"}
    final = invoice(eng, "INV-2026-00002")
    assert final["total"] == D("2000.00")
    (line,) = invoice_lines(eng, final["id"])
    assert (line["amount"], line["deposit_invoice_id"]) == (D("2000.00"), None)
    assert posting(eng, "sales_invoice", final["id"]) == [
        ("1200", "debit", D("2000.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None)]
    assert balance(eng, "2160") == D("0.00")


# 4. a deposit a standing final takes off cannot be cancelled; cancelling the final frees the quote to net it again
def test_a_netted_deposit_cannot_be_cancelled(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    convert(eng, owner, monkeypatch)

    no = refused(eng, owner, "cancel_invoice", {"invoice": "INV-2026-00001"}, "2026-11-21", monkeypatch)
    assert no["code"] == "deposit_netted", no
    assert no["text"] == "INV-2026-00001 is a deposit that INV-2026-00002 takes off; cancel INV-2026-00002 first."
    assert invoice(eng, "INV-2026-00001")["status"] == "paid"

    play(eng, owner, "cancel_invoice", {"invoice": "INV-2026-00002"}, "2026-11-21", monkeypatch)
    assert invoice(eng, "INV-2026-00002")["status"] == "cancelled"
    est = estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("open", None)

    _card, posted = convert(eng, owner, monkeypatch, day="2026-11-22")
    assert posted["data"] == {"number": "INV-2026-00003", "total": "1600.00"}
    held = invoice(eng, "INV-2026-00001")
    final = invoice(eng, "INV-2026-00003")
    _goods, less = invoice_lines(eng, final["id"])
    assert (less["amount"], less["note"], less["deposit_invoice_id"]) == (
        D("-400.00"), "Less deposit INV-2026-00001", held["id"])
    assert posting(eng, "sales_invoice", final["id"]) == [
        ("1200", "debit", D("1600.00"), "Bright Dental"),
        ("2160", "debit", D("400.00"), None),
        ("4100", "credit", D("2000.00"), None)]
    assert balance(eng, "2160") == D("0.00")
    assert estimate(eng)["converted_invoice_id"] == final["id"]


# 5. two deposits, a percent and an amount, both come off in the order they were asked
def test_two_deposits_both_come_off(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    first = deposit(eng, owner, monkeypatch, percent="10")
    second = deposit(eng, owner, monkeypatch, amount="300.00")
    assert (first["data"]["number"], first["data"]["total"]) == ("INV-2026-00001", "200.00")
    assert (second["data"]["number"], second["data"]["total"]) == ("INV-2026-00002", "300.00")
    (line,) = invoice_lines(eng, invoice(eng, "INV-2026-00002")["id"])
    assert line["note"] == "Deposit on EST-2026-00001"
    assert [None if r["percent"] is None else D(str(r["percent"])) for r in deposit_rows(eng)] == [D("10"), None]

    card, posted = convert(eng, owner, monkeypatch)
    assert [(label, value) for label, value in rows(card) if label == "Less deposit"] == [
        ("Less deposit", "INV-2026-00001: -200.00"), ("Less deposit", "INV-2026-00002: -300.00")]
    assert ("Total", "1,500.00 USD") in rows(card), rows(card)
    assert posted["data"] == {"number": "INV-2026-00003", "total": "1500.00"}
    final = invoice(eng, "INV-2026-00003")
    goods, less_first, less_second = invoice_lines(eng, final["id"])
    assert goods["amount"] == D("2000.00")
    assert [(ln["amount"], ln["note"], ln["deposit_invoice_id"]) for ln in (less_first, less_second)] == [
        (D("-200.00"), "Less deposit INV-2026-00001", invoice(eng, "INV-2026-00001")["id"]),
        (D("-300.00"), "Less deposit INV-2026-00002", invoice(eng, "INV-2026-00002")["id"])]
    assert by_account(posting(eng, "sales_invoice", final["id"])) == {
        ("1200", "debit"): D("1500.00"), ("2160", "debit"): D("500.00"), ("4100", "credit"): D("2000.00")}
    assert balance(eng, "2160") == D("0.00")


# 6. with no deposit the conversion's card, result and posting are exactly as before
def test_without_a_deposit_the_conversion_is_unchanged(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "convert_estimate", {"estimate": QUOTE}, "2026-11-20", monkeypatch)
    assert card["title"] == "Convert a quote to an invoice"
    assert [(label, value) for label, value in rows(card) if label != "Company"] == [
        ("Quote", "EST-2026-00001"),
        ("Customer", "Bright Dental"),
        ("Item", "1 x refit @ 2,000.00 = 2,000.00"),
        ("Tax", "No tax on any line."),
        ("Total", "2,000.00 USD"),
        ("Date", "20 Nov 2026"),
        ("Due", "20 Dec 2026")]
    assert "business_date" not in card
    assert [b["text"] for b in card["books"]] == ["Accounts Receivable (Bright Dental) +2,000.00",
                                                  "Sales +2,000.00"]
    assert [b["amount"] for b in card["books"]] == ["2000.00", "2000.00"]

    posted = approve(eng, owner, card)
    assert posted["data"] == {"number": "INV-2026-00001", "total": "2000.00"}
    assert posted["text"] == ("Converted quote EST-2026-00001 to invoice INV-2026-00001 "
                              "for Bright Dental: 2,000.00 USD, due 20 Dec 2026.")
    assert posted["amounts"] == [{"what": "total", "of": "INV-2026-00001",
                                  "value": "2000.00", "currency": "USD"}]
    (entry,) = posted["ledger"]
    assert (entry["date"], entry["voucher_type"]) == ("2026-11-20", "sales_invoice")
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in entry["lines"]] == [
        ("1200", "debit", "2000.00", "Bright Dental"),
        ("4100", "credit", "2000.00", None)]

    inv = invoice(eng, "INV-2026-00001")
    assert (inv["total"], inv["outstanding"], inv["status"]) == (D("2000.00"), D("2000.00"), "submitted")
    (line,) = invoice_lines(eng, inv["id"])
    assert (line["quantity"], line["rate"], line["amount"]) == (D("1"), D("2000.00"), D("2000.00"))
    assert posting(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", D("2000.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None)]
    est = estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", inv["id"])
