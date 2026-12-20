"""A cancelled order invoice gives the order its status back.

An order with delivered and invoiced goods shows completed; after its
invoice is cancelled it shows delivered (set_order_status in the cancel).
The database allows completed to delivered only when an invoice of that
order is cancelled in the same transaction; any other backward move,
including a direct update without a cancel, stays refused.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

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
    b = Books(engine, "Order Back Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main Warehouse", "10", "18.00", date(2026, 1, 1))
    return b


def _completed_order(b: Books) -> tuple[str, str]:
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 10}], delivery_date="2026-11-30")
    order = so.data["number"]
    _, d = b.run("deliver_order", order=order)
    assert d.status == "committed", d.text
    _, inv = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv.status == "committed", inv.text
    assert _order_status(b, order) == "completed"
    return order, inv.data["number"]


def test_cancelled_order_invoice_moves_order_back_to_delivered(engine):
    b = _books(engine)
    order, first = _completed_order(b)
    _, c = b.run("cancel_invoice", invoice=first)
    assert c.status == "committed", c.text
    assert _order_status(b, order) == "delivered"
    _, inv2 = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv2.status == "committed", inv2.text
    assert _order_status(b, order) == "completed"
    b.verify()


@pytest.mark.postgres_only("database triggers")
def test_direct_completed_to_delivered_without_cancel_is_refused(engine):
    b = _books(engine)
    order, _ = _completed_order(b)
    assert _order_status(b, order) == "completed"
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError) as caught:
            conn.execute(text("UPDATE sales_order SET status = 'delivered' "
                              "WHERE company_id = :company AND number = :number"),
                         {"company": b.company, "number": order})
    assert "sales_order: only its status changes, and only forward" in str(caught.value.orig), caught.value
    assert _order_status(b, order) == "completed"


@pytest.mark.postgres_only("database triggers")
def test_other_backward_moves_stay_refused(engine):
    b = _books(engine)
    order, first = _completed_order(b)
    _, c = b.run("cancel_invoice", invoice=first)
    assert c.status == "committed", c.text
    assert _order_status(b, order) == "delivered"
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError) as caught:
            conn.execute(text("UPDATE sales_order SET status = 'partly_delivered' "
                              "WHERE company_id = :company AND number = :number"),
                         {"company": b.company, "number": order})
    assert "sales_order: only its status changes, and only forward" in str(caught.value.orig), caught.value
    assert _order_status(b, order) == "delivered"
