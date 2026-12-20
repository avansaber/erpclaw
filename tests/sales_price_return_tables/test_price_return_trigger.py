"""The order status steps back only with a return of that order in the same transaction."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import new_id
from erpclaw_sales import tables as sales_t

from price_return_books import Books

D = Decimal
AT = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


def _order(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company,
            sales_t.order.c.number == number)).mappings().one())


def _delivery_of(b: Books, number: str) -> tuple[dict, list[dict]]:
    order = _order(b, number)
    with b.engine.connect() as conn:
        delivery = dict(conn.execute(select(sales_t.delivery).where(
            sales_t.delivery.c.company_id == b.company,
            sales_t.delivery.c.order_id == order["id"])).mappings().one())
        lines = [dict(r) for r in conn.execute(select(sales_t.delivery_line).where(
            sales_t.delivery_line.c.company_id == b.company,
            sales_t.delivery_line.c.delivery_id == delivery["id"])).mappings()]
    return delivery, lines


def _return_in(conn, b: Books, delivery: dict, lines: list[tuple[dict, str, str]], number: str) -> str:
    rid = new_id()
    total = sum((D(cost) for _, _, cost in lines), D("0"))
    conn.execute(sales_t.return_.insert().values(
        id=rid, company_id=b.company, number=number, delivery_id=delivery["id"],
        posting_date=date(2026, 11, 15), currency="USD", total_cost=total,
        operation_key=new_id(), created_by="owner", created_at=AT))
    for n, (line, qty, cost) in enumerate(lines, 1):
        conn.execute(sales_t.return_line.insert().values(
            id=new_id(), company_id=b.company, return_id=rid, line_no=n,
            delivery_line_id=line["id"], qty=D(qty), cost=D(cost), entry_id=new_id()))
    return rid


def _books(engine, name: str = "Back Cases Co") -> Books:
    b = Books(engine, name)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    return b


@pytest.mark.postgres_only("database triggers")
def test_a_step_back_without_a_return_refuses(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    assert _order(b, number)["status"] == "delivered"
    order = _order(b, number)
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'partly_delivered' WHERE id = :i"),
                         {"i": order["id"]})
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'submitted' WHERE id = :i"),
                         {"i": order["id"]})
    assert _order(b, number)["status"] == "delivered"


def test_a_part_return_steps_delivered_back_to_partly_delivered(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    order = _order(b, number)
    delivery, lines = _delivery_of(b, number)
    with b.engine.begin() as conn:
        _return_in(conn, b, delivery, [(lines[0], "1", "18.00")], "SR-2026-00001")
        conn.execute(text("UPDATE sales_order SET status = 'partly_delivered' WHERE id = :i"),
                     {"i": order["id"]})
    assert _order(b, number)["status"] == "partly_delivered"


def test_a_full_return_steps_back_to_submitted_and_then_cancels(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    order = _order(b, number)
    delivery, lines = _delivery_of(b, number)
    with b.engine.begin() as conn:
        _return_in(conn, b, delivery, [(lines[0], "4", "72.00")], "SR-2026-00001")
        conn.execute(text("UPDATE sales_order SET status = 'submitted' WHERE id = :i"),
                     {"i": order["id"]})
    assert _order(b, number)["status"] == "submitted"
    with b.engine.begin() as conn:
        conn.execute(text("UPDATE sales_order SET status = 'cancelled', cancelled_at = :d WHERE id = :i"),
                     {"d": date(2026, 11, 16), "i": order["id"]})
    assert _order(b, number)["status"] == "cancelled"


@pytest.mark.postgres_only("database triggers")
def test_a_part_return_leaves_cancel_refused(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    order = _order(b, number)
    delivery, lines = _delivery_of(b, number)
    with b.engine.begin() as conn:
        _return_in(conn, b, delivery, [(lines[0], "1", "18.00")], "SR-2026-00001")
        conn.execute(text("UPDATE sales_order SET status = 'partly_delivered' WHERE id = :i"),
                     {"i": order["id"]})
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'cancelled', cancelled_at = :d WHERE id = :i"),
                         {"d": date(2026, 11, 16), "i": order["id"]})


@pytest.mark.postgres_only("database triggers")
def test_a_return_of_another_order_does_not_open_the_step_back(engine):
    b = _books(engine)
    b.customer("Other Corp")
    _, first = b.run("create_sales_order", customer="Acme Corporation",
                     items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert first.status == "committed", first.text
    _, second = b.run("create_sales_order", customer="Other Corp",
                      items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert second.status == "committed", second.text
    _, dl1 = b.run("deliver_order", order=first.data["number"])
    assert dl1.status == "committed", dl1.text
    _, dl2 = b.run("deliver_order", order=second.data["number"])
    assert dl2.status == "committed", dl2.text
    order = _order(b, first.data["number"])
    delivery, lines = _delivery_of(b, second.data["number"])
    with b.engine.begin() as conn:
        _return_in(conn, b, delivery, [(lines[0], "2", "36.00")], "SR-2026-00001")
        with pytest.raises(DBAPIError, match="sales_order: only its status changes"):
            conn.execute(text("UPDATE sales_order SET status = 'submitted' WHERE id = :i"),
                         {"i": order["id"]})
    assert _order(b, first.data["number"])["status"] == "delivered"
