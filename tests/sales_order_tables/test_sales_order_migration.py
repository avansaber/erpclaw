"""The order tables migration: empty books and books with orders, the new checks, and two kinds side by side."""
from __future__ import annotations

import os
import sys
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backup"))
from backup_support import snapshot, upgradeable_books  # noqa: E402

from erpclaw_core import backup_reflect as br
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_sales import tables as sales_t
from erpclaw_sales.addresses import customer_address

from sales_order_tables_books import Books

D = Decimal


def _books_with_orders(engine) -> Books:
    b = Books(engine, "Migration Tables Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 6}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    return b


def test_empty_books_upgrade_to_the_new_order_tables(engine):
    upgradeable_books(engine, core_head(), "sales_0015")
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    head = br.chains()[1]["sales"][0]
    with engine.connect() as conn:
        assert head in applied_revisions(conn)
        names = [r["tablename"] for r in
                 conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
                 .mappings()]
        assert "sales_order_revision" in names
        cols = [r["column_name"] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'sales_order'"))
            .mappings()]
        for col in ("revision", "cancelled_at", "ship_to_address_id", "discount_percent",
                    "discount_amount", "import_ref"):
            assert col in cols, col


def test_books_with_orders_and_addresses_upgrade_with_defaults(engine):
    b = _books_with_orders(engine)
    with engine.connect() as conn:
        order_no = conn.execute(select(sales_t.order.c.number).where(
            sales_t.order.c.company_id == b.company)).scalar_one()
    upgradeable_books(engine, core_head(), "sales_0015")
    before = snapshot(engine)
    assert before["sales_order"], "the old books hold the order"
    assert before["sales_customer_address"], "the old books hold the address"
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    with engine.connect() as conn:
        order = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company,
            sales_t.order.c.number == order_no)).mappings().one())
        assert order["revision"] == 1
        assert order["cancelled_at"] is None
        assert order["ship_to_address_id"] is None
        assert order["discount_percent"] is None
        assert order["discount_amount"] is None
        assert order["import_ref"] is None
        lines = list(conn.execute(select(sales_t.order_line).where(
            sales_t.order_line.c.company_id == b.company,
            sales_t.order_line.c.order_id == order["id"])).mappings())
        assert len(lines) == 1
        assert dict(lines[0])["revision"] == 1
        assert dict(lines[0])["delivered_before_move"] == D("0")
        addr = dict(conn.execute(select(customer_address).where(
            customer_address.c.company_id == b.company)).mappings().one())
        assert addr["kind"] == "billing"
        revs = list(conn.execute(select(sales_t.order_revision)).mappings())
        assert revs == []


def test_each_new_check_refuses(engine):
    from datetime import datetime, timezone

    b = Books(engine, "Check Tables Co")
    cust_id = b.customer("Acme Corporation")
    item_id = b.item("Copper Wire", "28.00")
    base = {"id": new_id(), "company_id": b.company, "number": "SO-2026-00901",
            "customer_id": cust_id, "posting_date": date(2026, 11, 15),
            "delivery_date": date(2026, 11, 20), "currency": "USD", "total": D("56.00"),
            "status": "submitted", "operation_key": None,
            "created_at": datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)}
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_order_status"):
            conn.execute(sales_t.order.insert().values(**{**base, "number": "SO-2026-00902",
                                                          "status": "closed"}))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_order_discount_percent_range"):
            conn.execute(sales_t.order.insert().values(**{**base, "id": new_id(),
                                                          "number": "SO-2026-00903",
                                                          "discount_percent": D("100")}))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_order_discount_amount_sign"):
            conn.execute(sales_t.order.insert().values(**{**base, "id": new_id(),
                                                          "number": "SO-2026-00904",
                                                          "discount_amount": D("-1.00")}))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_order_revision"):
            conn.execute(sales_t.order.insert().values(**{**base, "id": new_id(),
                                                          "number": "SO-2026-00905", "revision": 0}))
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    with engine.connect() as conn:
        order = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company)).mappings().one())
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_order_line_revision"):
            conn.execute(sales_t.order_line.insert().values(
                id=new_id(), company_id=b.company, order_id=order["id"], currency="USD",
                line_no=9, item_id=item_id, quantity=D("1"), rate=D("28.00"),
                amount=D("28.00"), revision=0))
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.begin() as conn:
        cust = conn.execute(select(customer_address.c.customer_id).where(
            customer_address.c.company_id == b.company)).scalar_one()
        with pytest.raises(DBAPIError, match="uq_sales_customer_address_customer"):
            conn.execute(customer_address.insert().values(
                id=new_id(), company_id=b.company, customer_id=cust, address_line1="2 Main St",
                kind="billing"))


def test_a_billing_row_and_a_shipping_row_live_side_by_side(engine):
    b = Books(engine, "Two Kinds Co")
    b.customer("Acme Corporation")
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.begin() as conn:
        cust = conn.execute(select(customer_address.c.customer_id).where(
            customer_address.c.company_id == b.company,
            customer_address.c.kind == "billing")).scalar_one()
        conn.execute(customer_address.insert().values(
            id=new_id(), company_id=b.company, customer_id=cust, address_line1="9 Dock Rd",
            city="Mumbai", country="IN", kind="shipping"))
    with engine.connect() as conn:
        rows = sorted(conn.execute(select(customer_address.c.kind, customer_address.c.address_line1).where(
            customer_address.c.company_id == b.company)).all())
        assert rows == [("billing", "1 Main St"), ("shipping", "9 Dock Rd")]
