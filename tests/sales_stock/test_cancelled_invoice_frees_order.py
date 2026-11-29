"""A cancelled order invoice gives its delivered goods back to the order.

Flow: create_sales_order, deliver_order, create_invoice with the order, cancel_invoice,
then create_invoice with the order again. The second invoice must succeed: the order
counts as billed only the rows of invoices that are not cancelled. The re-invoice
moves no stock (the delivery already issued it) and the order ends completed.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_sales import tables as sales_t

from sales_books import Books

D = Decimal


def _order_status(b: Books, number: str) -> str:
    with b.engine.connect() as conn:
        return conn.execute(select(sales_t.order.c.status).where(
            sales_t.order.c.company_id == b.company, sales_t.order.c.number == number)).scalar_one()


def _invoice_row(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(sales_t.invoice).where(
            sales_t.invoice.c.company_id == b.company, sales_t.invoice.c.number == number)).mappings().one())


def _books(engine) -> Books:
    b = Books(engine, "Cancelled Order Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main Warehouse", "10", "18.00", date(2026, 1, 1))
    return b


def test_a_cancelled_order_invoice_frees_its_deliveries_for_reinvoicing(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 10}], delivery_date="2026-11-30")
    order = so.data["number"]
    _, d = b.run("deliver_order", order=order)
    assert d.status == "committed", d.text
    _, inv1 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv1.status == "committed", inv1.text
    first = inv1.data["number"]
    assert _order_status(b, order) == "completed"
    assert b.stock_rows(_invoice_row(b, first)["id"]) == []  # the order invoice moves no stock
    _, c = b.run("cancel_invoice", invoice=first)
    assert c.status == "committed", c.text
    cancelled = _invoice_row(b, first)
    assert (cancelled["status"], cancelled["outstanding"]) == ("cancelled", D("0.00"))
    # The fault: this refused nothing_to_invoice, telling the owner to invoice
    # without the order, which would issue the stock a second time.
    _, inv2 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv2.status == "committed", inv2.text
    row = _invoice_row(b, inv2.data["number"])
    assert (row["total"], row["outstanding"], row["status"]) == (D("280.00"), D("280.00"), "submitted")
    assert b.posting("sales_invoice", row["id"]) == sorted([
        ("1200", "Acme Corporation", D("280.00"), D("0.00")),
        ("4100", None, D("0.00"), D("280.00"))])  # the sale again, no cost again
    assert b.stock_rows(row["id"]) == []
    assert b.head("Copper Wire", "Main Warehouse") == (D(0), D("0.00"))  # out once, with the delivery
    assert _order_status(b, order) == "completed"
    b.verify()


def test_cancelling_one_of_two_order_invoices_frees_only_its_rows(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 10}], delivery_date="2026-11-30")
    order = so.data["number"]
    b.run("deliver_order", order=order, items=[{"item": "Copper Wire", "quantity": 6}], date="2026-10-10")
    _, inv1 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv1.status == "committed", inv1.text
    b.run("deliver_order", order=order, date="2026-10-12")
    _, inv2 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv2.status == "committed", inv2.text
    assert _invoice_row(b, inv1.data["number"])["total"] == D("168.00")
    assert _invoice_row(b, inv2.data["number"])["total"] == D("112.00")
    _, c = b.run("cancel_invoice", invoice=inv1.data["number"])
    assert c.status == "committed", c.text
    _, inv3 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv3.status == "committed", inv3.text
    row = _invoice_row(b, inv3.data["number"])
    assert (row["total"], row["outstanding"]) == (D("168.00"), D("168.00"))  # the freed 6 only
    assert b.stock_rows(row["id"]) == []
    assert b.head("Copper Wire", "Main Warehouse") == (D(0), D("0.00"))
    assert _order_status(b, order) == "completed"
    b.verify()
