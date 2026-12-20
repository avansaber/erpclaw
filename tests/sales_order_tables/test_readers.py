"""The live lines, the billing readers with two kinds, and the runtime rights."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_sales import tables as sales_t
from erpclaw_sales.addresses import customer_address
from erpclaw_sales.stock_sales import order_lines

from sales_order_tables_books import Books

D = Decimal


def test_order_lines_reads_only_the_live_revision(engine):
    b = Books(engine, "Live Lines Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    with engine.connect() as conn:
        order = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company)).mappings().one())
    with engine.connect() as look:
        from erpclaw_core import models as m

        found = {r["name"]: dict(r) for r in look.execute(select(m.item).where(
            m.item.c.company_id == b.company)).mappings()}
    with engine.begin() as conn:
        conn.execute(sales_t.order_revision.insert().values(
            id=new_id(), company_id=b.company, order_id=order["id"], currency=order["currency"],
            revision=1, delivery_date=order["delivery_date"], discount_percent=None,
            discount_amount=None, total=order["total"], ship_to_address_id=None,
            operation_key=new_id(),
            created_at=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)))
        conn.execute(text("UPDATE sales_order SET revision = 2, total = '101.00', "
                          "delivery_date = :d WHERE id = :i"),
                     {"d": date(2026, 11, 25), "i": order["id"]})
        conn.execute(sales_t.order_line.insert().values(
            id=new_id(), company_id=b.company, order_id=order["id"], currency="USD",
            line_no=1, item_id=found["Copper Wire"]["id"], quantity=D("2"),
            rate=D("28.00"), amount=D("56.00"), revision=2))
        conn.execute(sales_t.order_line.insert().values(
            id=new_id(), company_id=b.company, order_id=order["id"], currency="USD",
            line_no=2, item_id=found["Circuit Board"]["id"], quantity=D("1"),
            rate=D("45.00"), amount=D("45.00"), revision=2))
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        live = order_lines(ctx, order["id"])
        assert [(r["line_no"], r["revision"]) for r in live] == [(1, 2), (2, 2)]
        every = list(conn.execute(select(sales_t.order_line.c.line_no,
                                         sales_t.order_line.c.revision).where(
            sales_t.order_line.c.company_id == b.company,
            sales_t.order_line.c.order_id == order["id"])).all())
        assert sorted((r.line_no, r.revision) for r in every) == [(1, 1), (1, 2), (2, 2)]


def test_the_three_billing_readers_ignore_a_shipping_row(engine):
    from erpclaw_sales import SetBillingAddress, _billing_plan
    from erpclaw_sales.send import _billing_row_id
    from erpclaw_sales_documents.documents import billing_address

    b = Books(engine, "Billing Readers Co")
    b.customer("Acme Corporation")
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.begin() as conn:
        cust = conn.execute(select(customer_address.c.customer_id).where(
            customer_address.c.company_id == b.company,
            customer_address.c.kind == "billing")).scalar_one()
        billing_id = conn.execute(select(customer_address.c.id).where(
            customer_address.c.company_id == b.company,
            customer_address.c.kind == "billing")).scalar_one()
        conn.execute(customer_address.insert().values(
            id=new_id(), company_id=b.company, customer_id=cust, address_line1="9 Dock Rd",
            city="Mumbai", country="IN", kind="shipping"))
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        assert _billing_row_id(ctx, cust) == billing_id
        cust_row, stored, resolved = _billing_plan(ctx, SetBillingAddress(customer="Acme Corporation"))
        assert stored is not None and stored["id"] == billing_id
        assert resolved["address_line1"] == "1 Main St"
        assert billing_address(ctx, cust) is not None
        assert billing_address(ctx, cust)["address_line1"] == "1 Main St"


@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_may_not_update_the_new_order_columns_or_the_revision_table(engine, runtime_login):
    """The runtime may update the order's status, the columns an order change writes (revision, delivery date,
    total, discount and ship-to) and the cancel day, each by its own column grant; the order's trigger refuses any of
    them set alone. It may add a revision row and never change one."""
    b = Books(engine, "Runtime Tables Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    with engine.connect() as conn:
        order = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company)).mappings().one())
    shipping = new_id()
    with engine.begin() as conn:
        conn.execute(customer_address.insert().values(
            id=shipping, company_id=b.company, customer_id=order["customer_id"], address_line1="9 Dock Rd",
            city="Mumbai", country="IN", kind="shipping"))
    granted = {"revision": 2, "ship_to_address_id": shipping, "discount_percent": "10",
               "discount_amount": "5.60", "total": "50.40", "delivery_date": date(2026, 11, 25)}
    cancel_day = {"cancelled_at": date(2026, 11, 16)}
    changes = {**granted, **cancel_day}
    rt = make_engine(runtime_login)
    try:
        for column, value in granted.items():
            with rt.begin() as conn:
                with pytest.raises(DBAPIError, match="only its status changes, and only forward"):
                    conn.execute(text(f"UPDATE sales_order SET {column} = :v WHERE id = :i"),
                                 {"v": value, "i": order["id"]})
        with rt.begin() as conn:
            with pytest.raises(DBAPIError, match="only its status changes"):
                conn.execute(text("UPDATE sales_order SET cancelled_at = :v WHERE id = :i"),
                             {"v": date(2026, 11, 16), "i": order["id"]})
        with rt.begin() as conn:
            conn.execute(sales_t.order_revision.insert().values(
                id=new_id(), company_id=b.company, order_id=order["id"],
                currency=order["currency"], revision=1, delivery_date=order["delivery_date"],
                discount_percent=None, discount_amount=None, total=order["total"],
                ship_to_address_id=None, operation_key=new_id(),
                created_at=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)))
        with rt.begin() as conn:
            with pytest.raises(DBAPIError, match="permission denied"):
                conn.execute(text("UPDATE sales_order_revision SET total = '1.00'"))
        with rt.begin() as conn:
            with pytest.raises(DBAPIError, match="permission denied"):
                conn.execute(text("DELETE FROM sales_order_revision"))
    finally:
        rt.dispose()
    with engine.connect() as conn:
        updatable = conn.execute(text(
            "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = 'sales_order'::regclass AND a.attnum > 0 "
            "AND NOT a.attisdropped AND has_column_privilege(:r, 'sales_order', a.attname, 'UPDATE')"),
            {"r": make_url(runtime_login).username}).scalars().all()
        assert sorted(updatable) == sorted(["status", *granted, *cancel_day])
        kept = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.id == order["id"])).mappings().one())
        assert {column: kept[column] for column in changes} == {column: order[column] for column in changes}
        assert conn.execute(select(sales_t.order_revision.c.revision).where(
            sales_t.order_revision.c.order_id == order["id"])).scalars().all() == [1]
