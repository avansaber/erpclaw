"""The price and return tables migration: empty books and books with orders, deliveries and invoices."""
from __future__ import annotations

import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backup"))
from backup_support import snapshot, upgradeable_books  # noqa: E402

from sqlalchemy import select, text

from erpclaw_core import backup_reflect as br
from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_sales import tables as sales_t

from price_return_books import Books

NEW_TABLES = ("sales_price_list", "sales_item_price", "sales_customer_price", "sales_return",
              "sales_return_line")


def _books_with_documents(engine) -> Books:
    b = Books(engine, "Migration Price Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 6},
                         {"item": "Circuit Board", "quantity": 2}],
                  delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = b.run("deliver_order", order=so.data["number"],
                  items=[{"item": "Copper Wire", "quantity": 4}])
    assert dl.status == "committed", dl.text
    _, iv = b.run("create_invoice", customer="Acme Corporation", order=so.data["number"])
    assert iv.status == "committed", iv.text
    return b


def test_empty_books_gain_the_five_tables(engine):
    upgradeable_books(engine, core_head(), "sales_0016")
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    head = br.chains()[1]["sales"][0]
    assert "sales_0017" in br.chains()[1]["sales"]
    with engine.connect() as conn:
        assert head in applied_revisions(conn)
        names = [r["tablename"] for r in
                 conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
                 .mappings()]
        for table in NEW_TABLES:
            assert table in names, table
        cols = {r["column_name"] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'sales_return'"))
            .mappings()}
        assert {"id", "company_id", "number", "delivery_id", "posting_date", "currency",
                "total_cost", "operation_key", "created_by", "created_at"} <= cols
        cols = {r["column_name"] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'sales_item_price'"))
            .mappings()}
        assert {"id", "company_id", "price_list_id", "item_id", "rate", "updated_at"} <= cols


def test_books_with_orders_deliveries_and_invoices_keep_them(engine):
    b = _books_with_documents(engine)
    with engine.connect() as conn:
        order_no = conn.execute(select(sales_t.order.c.number).where(
            sales_t.order.c.company_id == b.company)).scalar_one()
        delivery_no = conn.execute(select(sales_t.delivery.c.number).where(
            sales_t.delivery.c.company_id == b.company)).scalar_one()
        invoice_no = conn.execute(select(sales_t.invoice.c.number).where(
            sales_t.invoice.c.company_id == b.company)).scalar_one()
    upgradeable_books(engine, core_head(), "sales_0016")
    before = snapshot(engine)
    assert before["sales_order"], "the old books hold the order"
    assert before["sales_delivery"], "the old books hold the delivery"
    assert before["sales_invoice"], "the old books hold the invoice"
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    with engine.connect() as conn:
        order = dict(conn.execute(select(sales_t.order).where(
            sales_t.order.c.company_id == b.company,
            sales_t.order.c.number == order_no)).mappings().one())
        assert order["status"] == "partly_delivered"
        delivery = dict(conn.execute(select(sales_t.delivery).where(
            sales_t.delivery.c.company_id == b.company,
            sales_t.delivery.c.number == delivery_no)).mappings().one())
        assert delivery["order_id"] == order["id"]
        invoice = dict(conn.execute(select(sales_t.invoice).where(
            sales_t.invoice.c.company_id == b.company,
            sales_t.invoice.c.number == invoice_no)).mappings().one())
        assert invoice["status"] == "submitted"
        for table in NEW_TABLES:
            found = list(conn.execute(text(f'SELECT id FROM "{table}"')).mappings())
            assert found == [], table
