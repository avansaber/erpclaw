"""The order rule in the database: cancel, revisions, and the kept back case."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import new_id
from erpclaw_sales import tables as sales_t

from sales_order_tables_books import Books

D = Decimal


def _order(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company,
            sales_t.order.c.number == number)).mappings().one())


def _books(engine) -> Books:
    b = Books(engine, "Trigger Tables Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    return b


def _revision_row(b: Books, order: dict, key: str | None = None) -> None:
    with b.engine.begin() as conn:
        conn.execute(sales_t.order_revision.insert().values(
            id=new_id(), company_id=b.company, order_id=order["id"], currency=order["currency"],
            revision=order["revision"], delivery_date=order["delivery_date"],
            discount_percent=order["discount_percent"], discount_amount=order["discount_amount"],
            total=order["total"], ship_to_address_id=order["ship_to_address_id"],
            operation_key=key or new_id(),
            created_at=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)))


@pytest.mark.postgres_only("database triggers")
def test_a_cancel_with_a_delivery_refuses(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    order = _order(b, number)
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'cancelled', cancelled_at = :d "
                              "WHERE id = :i"), {"d": date(2026, 11, 16), "i": order["id"]})
    assert _order(b, number)["status"] != "cancelled"


@pytest.mark.postgres_only("database triggers")
def test_a_second_change_of_a_cancelled_order_refuses(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    order = _order(b, number)
    with b.engine.begin() as conn:
        conn.execute(text("UPDATE sales_order SET status = 'cancelled', cancelled_at = :d WHERE id = :i"),
                     {"d": date(2026, 11, 16), "i": order["id"]})
    assert _order(b, number)["status"] == "cancelled"
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET delivery_date = :d WHERE id = :i"),
                         {"d": date(2026, 11, 25), "i": order["id"]})
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'submitted' WHERE id = :i"),
                         {"i": order["id"]})


@pytest.mark.postgres_only("database triggers")
def test_a_total_change_without_a_revision_row_refuses(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    order = _order(b, number)
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET total = '1.00' WHERE id = :i"), {"i": order["id"]})
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET total = '1.00', revision = 2 WHERE id = :i"),
                         {"i": order["id"]})
    with b.engine.begin() as conn:
        conn.execute(sales_t.order_revision.insert().values(
            id=new_id(), company_id=b.company, order_id=order["id"], currency=order["currency"],
            revision=order["revision"], delivery_date=order["delivery_date"],
            discount_percent=None, discount_amount=None, total=order["total"],
            ship_to_address_id=None, operation_key=new_id(),
            created_at=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)))
        conn.execute(text("UPDATE sales_order SET total = '1.00', revision = 2 WHERE id = :i"),
                     {"i": order["id"]})
    assert _order(b, number)["revision"] == 2


@pytest.mark.postgres_only("database triggers")
def test_a_jump_of_two_revisions_refuses(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    order = _order(b, number)
    _revision_row(b, order)
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET revision = 3 WHERE id = :i"), {"i": order["id"]})
    assert _order(b, number)["revision"] == 1


def test_a_cancelled_order_invoice_still_moves_the_order_back(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    _, iv = b.run("create_invoice", customer="Acme Corporation", order=number)
    assert iv.status == "committed", iv.text
    assert _order(b, number)["status"] == "completed"
    _, cc = b.run("cancel_invoice", invoice=iv.data["number"])
    assert cc.status == "committed", cc.text
    assert _order(b, number)["status"] == "delivered"
