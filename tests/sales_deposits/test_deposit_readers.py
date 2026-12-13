"""What the reports, figures and documents say about a deposit and the final invoice that nets it.

A paid deposit and its final leave one open invoice; the statement closes at the final's open amount; a deposit is
no sale, so the sales figure and the income by customer count the goods of the final in the final's month; a
percent discount on a netted final is a percent of its outstanding; the final's document prints the deduction.
Fresh made-up books, through the door.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_sales import tables as t

from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import D, act, approve, convert, deposit, invoice, pay, quote, read, rows

NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
DECEMBER = {"kind": "from_to", "start": "2026-12-01", "end": "2026-12-31"}


def _paid_and_converted(eng, owner, monkeypatch) -> None:
    """A 20% deposit (400.00) paid on 2026-11-18, the quote converted on 2026-11-20: INV-2026-00002, 1,600.00."""
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    convert(eng, owner, monkeypatch)


def _aged(eng, owner, monkeypatch) -> dict:
    return read(eng, owner, "get_report", {"report": "aged_receivables"}, "2026-11-20", monkeypatch)["data"]


def _metric(eng, owner, monkeypatch, name, period=None, day="2026-11-20") -> str | None:
    fields = {"metric": name} if period is None else {"metric": name, "period": dict(period)}
    return read(eng, owner, "get_metric", fields, day, monkeypatch)["data"]["value"]


# 15. a paid deposit and its final are one open invoice; unpaid, both are owed
def test_receivables_show_one_open_invoice(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    convert(eng, owner, monkeypatch)
    unpaid = _aged(eng, owner, monkeypatch)
    assert sorted((r["invoice"], r["outstanding"]) for r in unpaid["rows"]) == [
        ("INV-2026-00001", "400.00"), ("INV-2026-00002", "1600.00")], unpaid["rows"]
    assert unpaid["total"] == "2000.00"
    assert _metric(eng, owner, monkeypatch, "receivables") == "2000.00"

    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-20")
    paid = _aged(eng, owner, monkeypatch)
    assert [(r["invoice"], r["outstanding"]) for r in paid["rows"]] == [("INV-2026-00002", "1600.00")], paid["rows"]
    assert paid["total"] == "1600.00"
    assert _metric(eng, owner, monkeypatch, "receivables") == "1600.00"


# 16. the customer's statement closes at the final's open amount
def test_the_statement_closes_at_the_final_amount(books, monkeypatch):
    eng, owner = books
    _paid_and_converted(eng, owner, monkeypatch)
    out = read(eng, owner, "get_customer_statement",
               {"customer": "Bright Dental", "from": "2026-11-01", "to": "2026-11-20"}, "2026-11-20", monkeypatch)
    data = out["data"]
    assert data["closing"] == "1600.00", data
    assert (data["opening"], data["invoiced"], data["paid"]) == ("0.00", "2000.00", "400.00"), data


# 17. a deposit is no sale: the final counts its goods, in its own month
def test_a_deposit_is_no_sale(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    convert(eng, owner, monkeypatch, day="2026-12-01")
    assert invoice(eng, "INV-2026-00002")["total"] == D("1600.00")

    november = _metric(eng, owner, monkeypatch, "sales", NOVEMBER, day="2026-12-01")
    assert november is None or D(november) == 0, november
    assert _metric(eng, owner, monkeypatch, "sales", DECEMBER, day="2026-12-01") == "2000.00"
    assert _metric(eng, owner, monkeypatch, "invoice_count", NOVEMBER, day="2026-12-01") == "1"
    assert _metric(eng, owner, monkeypatch, "invoice_count", DECEMBER, day="2026-12-01") == "1"

    income = read(eng, owner, "get_report", {"report": "income_by_customer", "period": dict(NOVEMBER)},
                  "2026-12-01", monkeypatch)["data"]
    assert "Bright Dental" not in [r["customer"] for r in income["rows"]], income["rows"]
    income = read(eng, owner, "get_report", {"report": "income_by_customer", "period": dict(DECEMBER)},
                  "2026-12-01", monkeypatch)["data"]
    (row,) = [r for r in income["rows"] if r["customer"] == "Bright Dental"]
    assert row["invoiced"] == "2000.00", row


# 18. a percent discount on a netted final is a percent of its outstanding
def test_a_percent_discount_on_the_final_is_of_the_outstanding(books, monkeypatch):
    eng, owner = books
    _paid_and_converted(eng, owner, monkeypatch)
    card = act(eng, owner, "apply_invoice_discount",
               {"invoice": "INV-2026-00002", "percent": 10}, "2026-11-20", monkeypatch)
    assert ("New outstanding", "1,440.00 USD") in rows(card), rows(card)
    approve(eng, owner, card)
    final = invoice(eng, "INV-2026-00002")
    assert final["outstanding"] == D("1440.00")
    with eng.connect() as conn:
        (amount,) = conn.execute(select(t.discount.c.amount).where(
            t.discount.c.invoice_id == final["id"])).scalars().all()
    assert D(str(amount)) == D("160.00")


# 19. the final's document prints the deduction line with its note and its figure
def test_the_final_document_prints_the_deduction(books, monkeypatch):
    eng, owner = books
    _paid_and_converted(eng, owner, monkeypatch)
    doc = read(eng, owner, "get_invoice_document", {"invoice": "INV-2026-00002"}, "2026-11-20", monkeypatch)
    text = doc["text"]
    goods = "1 x refit @ 2,000.00 = 2,000.00."
    less = "1 x Less deposit INV-2026-00001 @ -400.00 = -400.00."
    assert goods in text and less in text, text
    assert text.index(goods) < text.index(less), text
    assert "Total 1,600.00." in text, text
    assert doc["data"]["total"] == "1600.00", doc["data"]
