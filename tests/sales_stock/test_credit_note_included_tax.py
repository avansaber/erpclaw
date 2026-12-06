"""A credit note on an invoice whose tax is included in the price credits the invoice's own figures, with the
included tax inside the amount, never added on top of it: 2 Widget at 60.00 with 20% tax included is 100.00 sales
and 20.00 tax, 120.00 in all, so crediting everything is 120.00 and one Widget back is 60.00 (50.00 sales, 10.00
tax). With a 10% invoice discount as well, crediting everything is that invoice's total."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_sales import tables as t

from sales_books import Books

D = Decimal


def _included_invoice(engine, name: str, **discount) -> tuple[Books, dict]:
    """Books in USD with one submitted invoice: 2 Widget at 60.00, with 20% tax included in the price."""
    books = Books(engine, name)
    books.customer("Included Customer")
    books.warehouse("Included Store", default=True)
    books.item("Widget", "60.00")
    books.receive("Widget", "Included Store", "10", "20.00", date(2026, 10, 25))
    _, rate = books.run("add_tax_rate", name="Included Tax 20", kind="sale", rate="20", price_included=True)
    assert rate.status == "committed", rate.text
    _, inv = books.run("create_invoice", customer="Included Customer",
                       items=[{"item": "Widget", "quantity": 2, "taxes": ["Included Tax 20"]}], **discount)
    assert inv.status == "committed", inv.text
    return books, inv.data


def _legs(books: Books, number: str) -> tuple[Decimal, Decimal, Decimal]:
    """A credit note's posting, by the kind of account it touches: (income debited, tax liability debited,
    receivable credited)."""
    cn, p, le, a = t.credit_note, m.posting, m.ledger_entry, m.account
    with books.engine.connect() as conn:
        cid = conn.execute(select(cn.c.id).where(cn.c.company_id == books.company, cn.c.number == number)).scalar_one()
        rows = conn.execute(select(a.c.root_type, a.c.number, le.c.debit, le.c.credit).join(
            le, le.c.account_id == a.c.id).join(p, p.c.id == le.c.posting_id).where(
            p.c.company_id == books.company, p.c.voucher_type == "sales_credit_note", p.c.voucher_id == cid)).all()
    income = sum((D(r.debit or 0) - D(r.credit or 0) for r in rows if r.root_type == "income"), D("0.00"))
    tax = sum((D(r.debit or 0) - D(r.credit or 0) for r in rows if r.root_type == "liability"), D("0.00"))
    owed = sum((D(r.credit or 0) - D(r.debit or 0) for r in rows if r.number == "1200"), D("0.00"))
    return income, tax, owed


def _receivable(books: Books, customer: str) -> Decimal:
    """What the customer owes on the receivable account: its debits less its credits."""
    le, a = m.ledger_entry, m.account
    with books.engine.connect() as conn:
        rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id).where(
            a.c.company_id == books.company, a.c.number == "1200", le.c.party_id == books.ids[customer])).all()
    return sum((D(r.debit or 0) - D(r.credit or 0) for r in rows), D("0.00"))


def test_everything_on_an_included_tax_invoice_credits_its_total(engine):
    books, inv = _included_invoice(engine, "Included Everything")
    assert inv["total"] == "120.00", inv
    _, out = books.run("create_credit_note", invoice=inv["number"], everything=True)
    assert out.status == "committed", out.text
    assert out.data["total"] == "120.00", out.data
    assert _legs(books, out.data["number"]) == (D("100.00"), D("20.00"), D("120.00"))
    assert _receivable(books, "Included Customer") == D("0.00")


def test_one_of_two_units_credits_half_the_line_with_its_included_tax(engine):
    books, inv = _included_invoice(engine, "Included One")
    _, first = books.run("create_credit_note", invoice=inv["number"], items=[{"item": "Widget", "quantity": 1}])
    assert first.status == "committed", first.text
    assert first.data["total"] == "60.00", first.data
    assert _legs(books, first.data["number"]) == (D("50.00"), D("10.00"), D("60.00"))

    _, rest = books.run("create_credit_note", invoice=inv["number"], everything=True)
    assert rest.status == "committed", rest.text
    assert rest.data["total"] == "60.00", rest.data
    assert _legs(books, rest.data["number"]) == (D("50.00"), D("10.00"), D("60.00"))
    assert _receivable(books, "Included Customer") == D("0.00")


def test_everything_on_a_discounted_included_tax_invoice_credits_its_total(engine):
    books, inv = _included_invoice(engine, "Included Discount", discount_percent="10")
    assert inv["total"] == "108.00", inv
    _, out = books.run("create_credit_note", invoice=inv["number"], everything=True)
    assert out.status == "committed", out.text
    assert out.data["total"] == inv["total"], out.data
    assert _legs(books, out.data["number"]) == (D("90.00"), D("18.00"), D("108.00"))
    assert _receivable(books, "Included Customer") == D("0.00")
