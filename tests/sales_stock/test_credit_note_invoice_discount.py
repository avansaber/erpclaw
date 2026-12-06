"""A credit note on an invoice with an invoice discount credits each line at its net less its share of that
discount, the share the invoice's posting took: two Widget at 50.00 with 10% off is 90.00, so one Widget back is
45.00, the other Widget is 45.00 more, and crediting everything is the invoice's 90.00. The customer then owes
nothing."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m

from sales_books import Books

D = Decimal


def _discounted_invoice(engine, name: str) -> tuple[Books, str]:
    """Books in USD with one submitted invoice: 2 Widget at 50.00, 10% off, 90.00."""
    books = Books(engine, name)
    books.customer("Discount Customer")
    books.warehouse("Discount Store", default=True)
    books.item("Widget", "50.00")
    books.receive("Widget", "Discount Store", "10", "20.00", date(2026, 10, 25))
    _, out = books.run("create_invoice", customer="Discount Customer",
                       items=[{"item": "Widget", "quantity": 2}], discount_percent="10", submit=True)
    assert out.status == "committed", out.text
    assert out.data["total"] == "90.00", out.data
    return books, out.data["number"]


def _receivable(books: Books, customer: str) -> Decimal:
    """What the customer owes on the receivable account: its debits less its credits."""
    le, a = m.ledger_entry, m.account
    with books.engine.connect() as conn:
        rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id).where(
            a.c.company_id == books.company, a.c.number == "1200", le.c.party_id == books.ids[customer])).all()
    return sum((D(r.debit or 0) - D(r.credit or 0) for r in rows), D("0.00"))


def test_one_widget_back_then_the_other_each_credit_their_discounted_share(engine):
    books, number = _discounted_invoice(engine, "Discount Credit")
    _, first = books.run("create_credit_note", invoice=number, items=[{"item": "Widget", "quantity": 1}])
    assert first.status == "committed", first.text
    assert first.data["total"] == "45.00", first.data

    _, second = books.run("create_credit_note", invoice=number, items=[{"item": "Widget", "quantity": 1}])
    assert second.status == "committed", second.text
    assert second.data["total"] == "45.00", second.data

    assert _receivable(books, "Discount Customer") == D("0.00")


def test_everything_on_a_discounted_invoice_credits_its_total(engine):
    books, number = _discounted_invoice(engine, "Discount Everything")
    _, out = books.run("create_credit_note", invoice=number, everything=True)
    assert out.status == "committed", out.text
    assert out.data["total"] == "90.00", out.data
    assert _receivable(books, "Discount Customer") == D("0.00")


def test_an_invoice_from_a_discounted_order_credits_its_discount_share(engine):
    books = Books(engine, "Discount Order")
    books.customer("Discount Customer")
    books.warehouse("Discount Store", default=True)
    books.item("Widget", "50.00")
    books.receive("Widget", "Discount Store", "10", "20.00", date(2026, 10, 25))
    _, so = books.run("create_sales_order", customer="Discount Customer", items=[{"item": "Widget", "quantity": 2}],
                      discount_percent="10", delivery_date="2026-10-26")
    assert so.status == "committed", so.text
    books.run("deliver_order", order=so.data["number"], date="2026-10-26")
    _, inv = books.run("create_invoice", customer="Discount Customer", order=so.data["number"])
    assert inv.status == "committed", inv.text
    assert inv.data["total"] == "90.00", inv.data

    _, first = books.run("create_credit_note", invoice=inv.data["number"], items=[{"item": "Widget", "quantity": 1}])
    assert first.status == "committed", first.text
    assert first.data["total"] == "45.00", first.data
    _, rest = books.run("create_credit_note", invoice=inv.data["number"], everything=True)
    assert rest.status == "committed", rest.text
    assert rest.data["total"] == "45.00", rest.data
    assert _receivable(books, "Discount Customer") == D("0.00")


def test_a_taxed_discounted_invoice_credits_its_discounted_untaxed_and_its_tax(engine):
    books = Books(engine, "Discount Taxed")
    books.customer("Discount Customer")
    books.warehouse("Discount Store", default=True)
    books.item("Widget", "50.00")
    books.receive("Widget", "Discount Store", "10", "20.00", date(2026, 10, 25))
    _, rate = books.run("add_tax_rate", name="Sales Tax 10", kind="sale", rate="10")
    assert rate.status == "committed", rate.text
    _, inv = books.run("create_invoice", customer="Discount Customer",
                       items=[{"item": "Widget", "quantity": 2, "taxes": ["Sales Tax 10"]}], discount_percent="10")
    assert inv.status == "committed", inv.text
    assert inv.data["total"] == "99.00", inv.data

    _, first = books.run("create_credit_note", invoice=inv.data["number"], items=[{"item": "Widget", "quantity": 1}])
    assert first.status == "committed", first.text
    assert first.data["total"] == "49.50", first.data
    _, second = books.run("create_credit_note", invoice=inv.data["number"], items=[{"item": "Widget", "quantity": 1}])
    assert second.status == "committed", second.text
    assert second.data["total"] == "49.50", second.data
    assert _receivable(books, "Discount Customer") == D("0.00")
