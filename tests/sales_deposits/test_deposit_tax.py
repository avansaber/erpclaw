"""A taxed deposit comes off the final invoice at its own stored tax.

The deduction mirrors the deposit's stored tax rows, negated, with the same tax version: never a tax computed again
at the conversion's date. So the tax collected on the deposit comes off once, an included tax as well as an added
one, and the tax report counts each in its own period. Fresh made-up books, through the door.
"""
from __future__ import annotations

from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import (D, QUOTE, TODAY, act, approve, balance, convert, deposit, invoice, invoice_lines, pay,
                           play, posting, quote, read, rows, tax_account, tax_rows, tax_versions)

NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
DECEMBER = {"kind": "from_to", "start": "2026-12-01", "end": "2026-12-31"}
BOTH = {"kind": "from_to", "start": "2026-11-01", "end": "2026-12-31"}


def _sorted(lines):
    return sorted(lines, key=lambda r: (r[0], r[1]))


def _owed(eng, owner, monkeypatch, period, day) -> str:
    out = read(eng, owner, "get_metric", {"metric": "tax_owed", "period": dict(period)}, day, monkeypatch)
    return next(r["value"] for r in out["data"]["rows"] if r["name"] == "VAT")


# 7. an added tax on the deposit is taken off the final with the deposit
def test_a_taxed_deposit_comes_off_at_the_same_tax(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01", monkeypatch)
    vat = tax_account(eng, "VAT")
    (version,) = tax_versions(eng, "VAT")
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit",
               {"estimate": QUOTE, "percent": "20", "account": "2160", "taxes": ["VAT"]}, TODAY, monkeypatch)
    assert ("Tax", "VAT on 400.00 = 80.00") in rows(card), rows(card)
    assert ("Total", "480.00 USD") in rows(card), rows(card)
    assert sorted(b["amount"] for b in card["books"]) == ["400.00", "480.00", "80.00"], card["books"]
    posted = approve(eng, owner, card)
    assert posted["data"] == {"number": "INV-2026-00001", "estimate": QUOTE, "total": "480.00"}
    assert posted["text"] == ("Requested a deposit on quote EST-2026-00001 for Bright Dental: "
                              "invoice INV-2026-00001, 480.00 USD, due 17 Dec 2026.")
    held = invoice(eng, "INV-2026-00001")
    assert held["total"] == D("480.00")
    assert posting(eng, "sales_invoice", held["id"]) == _sorted([
        ("1200", "debit", D("480.00"), "Bright Dental"),
        ("2160", "credit", D("400.00"), None),
        (vat, "credit", D("80.00"), None)])
    assert tax_rows(eng, held["id"]) == [("base", D("400.00"), version["id"]), ("tax", D("80.00"), version["id"])]

    pay(eng, owner, monkeypatch, "INV-2026-00001", "480.00", day="2026-11-18")
    card, posted = convert(eng, owner, monkeypatch)
    assert ("Less deposit", "INV-2026-00001: -400.00 plus VAT -80.00") in rows(card), rows(card)
    assert ("Total", "1,520.00 USD") in rows(card), rows(card)
    assert sorted(b["amount"] for b in card["books"]) == ["1520.00", "2000.00", "400.00", "80.00"], card["books"]
    books_text = [b["text"] for b in card["books"]]
    assert "Accounts Receivable (Bright Dental) +1,520.00" in books_text, books_text
    assert "Customer Deposits (2160) -400.00" in books_text, books_text
    assert any("VAT" in text and text.endswith(f"({vat}) -80.00") for text in books_text), books_text
    assert posted["data"] == {"number": "INV-2026-00002", "total": "1520.00"}
    final = invoice(eng, "INV-2026-00002")
    assert (final["total"], final["outstanding"]) == (D("1520.00"), D("1520.00"))
    assert posting(eng, "sales_invoice", final["id"]) == _sorted([
        ("1200", "debit", D("1520.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None),
        ("2160", "debit", D("400.00"), None),
        (vat, "debit", D("80.00"), None)])
    assert tax_rows(eng, final["id"]) == [("base", D("-400.00"), version["id"]),
                                          ("tax", D("-80.00"), version["id"])]
    assert balance(eng, "2160") == D("0.00")
    assert balance(eng, vat) == D("0.00")


# 7b. an included tax is inside the deposit's line amount, and comes off inside the deduction
def test_a_price_included_deposit_tax_comes_off(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20", "price_included": True},
         "2025-01-01", monkeypatch)
    vat = tax_account(eng, "VAT")
    (version,) = tax_versions(eng, "VAT")
    quote(eng, owner, monkeypatch)
    posted = deposit(eng, owner, monkeypatch, amount="480.00", taxes=["VAT"])
    assert (posted["data"]["number"], posted["data"]["total"]) == ("INV-2026-00001", "480.00"), posted["data"]
    held = invoice(eng, "INV-2026-00001")
    (line,) = invoice_lines(eng, held["id"])
    assert line["amount"] == D("480.00")
    assert posting(eng, "sales_invoice", held["id"]) == _sorted([
        ("1200", "debit", D("480.00"), "Bright Dental"),
        ("2160", "credit", D("400.00"), None),
        (vat, "credit", D("80.00"), None)])
    assert tax_rows(eng, held["id"]) == [("base", D("400.00"), version["id"]), ("tax", D("80.00"), version["id"])]

    card, posted = convert(eng, owner, monkeypatch)
    assert ("Total", "1,520.00 USD") in rows(card), rows(card)
    assert sorted(b["amount"] for b in card["books"]) == ["1520.00", "2000.00", "400.00", "80.00"], card["books"]
    assert posted["data"] == {"number": "INV-2026-00002", "total": "1520.00"}
    final = invoice(eng, "INV-2026-00002")
    _goods, less = invoice_lines(eng, final["id"])
    assert less["amount"] == D("-480.00")
    assert posting(eng, "sales_invoice", final["id"]) == _sorted([
        ("1200", "debit", D("1520.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None),
        ("2160", "debit", D("400.00"), None),
        (vat, "debit", D("80.00"), None)])
    assert tax_rows(eng, final["id"]) == [("base", D("-400.00"), version["id"]),
                                          ("tax", D("-80.00"), version["id"])]
    assert balance(eng, "2160") == D("0.00")
    assert balance(eng, vat) == D("0.00")


# 8. a rate change between the deposit and the conversion never moves the deduction
def test_the_deduction_keeps_the_deposits_tax_version(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01", monkeypatch)
    vat = tax_account(eng, "VAT")
    quote(eng, owner, monkeypatch)
    posted = deposit(eng, owner, monkeypatch, percent="20", taxes=["VAT"])
    assert posted["data"]["total"] == "480.00", posted["data"]
    play(eng, owner, "change_tax_rate", {"tax": "VAT", "rate": "25", "start": "2026-11-18"}, TODAY, monkeypatch)
    first, second = tax_versions(eng, "VAT")
    assert (first["rate"], second["rate"]) == ("20", "25")
    held = invoice(eng, "INV-2026-00001")
    assert tax_rows(eng, held["id"]) == [("base", D("400.00"), first["id"]), ("tax", D("80.00"), first["id"])]

    card, posted = convert(eng, owner, monkeypatch, day="2026-12-01")
    assert ("Less deposit", "INV-2026-00001: -400.00 plus VAT -80.00") in rows(card), rows(card)
    assert posted["data"] == {"number": "INV-2026-00002", "total": "1520.00"}
    final = invoice(eng, "INV-2026-00002")
    assert final["posting_date"].isoformat() == "2026-12-01"
    assert tax_rows(eng, final["id"]) == [("base", D("-400.00"), first["id"]), ("tax", D("-80.00"), first["id"])]
    assert posting(eng, "sales_invoice", final["id"]) == _sorted([
        ("1200", "debit", D("1520.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None),
        ("2160", "debit", D("400.00"), None),
        (vat, "debit", D("80.00"), None)])

    assert _owed(eng, owner, monkeypatch, NOVEMBER, "2026-12-01") == "80.00"
    assert _owed(eng, owner, monkeypatch, DECEMBER, "2026-12-01") == "-80.00"
    assert _owed(eng, owner, monkeypatch, BOTH, "2026-12-01") == "0.00"
