"""The base books and the demo history they grow into.

The `base_books` fixture gives one company with its customers and items
and no documents; the `engine` fixture gives the same company with the
seed's twelve invoices and six payments.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_sales import tables as sales_tables

CUSTOMER_NAMES = ["Acme Corporation", "Hooli", "Initech", "Pied Piper", "Wayne Enterprises"]
ITEM_NAMES = ["Circuit Board", "Copper Wire", "Motor Housing Unit"]


def test_base_books_hold_company_customers_items_and_no_documents(base_books):
    with base_books.connect() as conn:
        company = conn.execute(select(m.company)).mappings().one()
        assert company["name"] == "Stark Manufacturing"
        parties = conn.execute(select(m.party)).mappings().all()
        assert sorted(p["name"] for p in parties) == CUSTOMER_NAMES
        assert {p["kind"] for p in parties} == {"customer"}
        items = conn.execute(select(m.item)).mappings().all()
        assert sorted(i["name"] for i in items) == ITEM_NAMES
        assert conn.execute(select(m.posting)).all() == []
        assert conn.execute(select(sales_tables.invoice)).all() == []
        assert conn.execute(select(sales_tables.payment)).all() == []


def test_engine_books_hold_the_seed_history(engine):
    with engine.connect() as conn:
        invoices = conn.execute(select(sales_tables.invoice)).mappings().all()
        assert len(invoices) == 12
        statuses = sorted(i["status"] for i in invoices)
        assert statuses.count("cancelled") == 1
        assert statuses.count("draft") == 1
        payments = conn.execute(select(sales_tables.payment)).mappings().all()
        assert len(payments) == 6
