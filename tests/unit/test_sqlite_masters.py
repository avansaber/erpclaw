"""Byte-order name sort and held prefix match on SQLite.

Every test here runs on a local SQLite file. None needs a server.
PostgreSQL keeps today's behaviour.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.dialect import create_sqlite_schema
from erpclaw_core.masters import create_item, create_party, master_page
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year

# Insertion order is scrambled on purpose. Byte order puts upper-case
# ASCII first, then lower-case, then non-ASCII by their UTF-8 bytes.
NAMES = ["zebra", "Éclair", "apple pie", "Apple", "Äpfel", "apple", "Zebra"]


def byte_order(names):
    return sorted(names, key=lambda name: name.encode("utf-8"))


def ready_books(tmp_path, name="books.db"):
    """Fresh SQLite books, one ready company, 2026 open."""
    url = "sqlite:///" + str(tmp_path / name)
    engine = make_engine(url, create=True)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return engine, cid


def add_customers(engine, cid):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for name in NAMES:
            create_party(ctx, "customer", name)


def test_master_page_byte_order_sqlite(tmp_path):
    """Mixed case and non-ASCII names list in byte order."""
    engine, cid = ready_books(tmp_path)
    add_customers(engine, cid)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        count, rows = master_page(ctx, "customer", 0, 25)
        assert count == len(NAMES)
        assert [row["name"] for row in rows] == byte_order(NAMES)
        # The zero-limit count call the contracts make still works.
        count, rows = master_page(ctx, "customer", 0, 0)
        assert count == len(NAMES) and rows == []


def test_master_page_page_boundary_sqlite(tmp_path):
    """Pages split the byte order with no gap or repeat."""
    engine, cid = ready_books(tmp_path)
    add_customers(engine, cid)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pages = []
        for offset in (0, 3, 6):
            count, rows = master_page(ctx, "customer", offset, 3)
            assert count == len(NAMES)
            pages.append([row["name"] for row in rows])
        assert [name for page in pages for name in page] == byte_order(NAMES)
        assert pages[0] == byte_order(NAMES)[:3]
        assert pages[2] == byte_order(NAMES)[6:]


def test_master_page_filtered_branches_sqlite(tmp_path):
    """The name-filter and item-query branches keep byte order and paging."""
    engine, cid = ready_books(tmp_path)
    add_customers(engine, cid)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        count, rows = master_page(ctx, "customer", 0, 2, name_filter="apple")
        assert count == 3
        assert [row["name"] for row in rows] == byte_order(
            ["Apple", "apple", "apple pie"])[:2]
        count, rows = master_page(ctx, "customer", 2, 2, name_filter="apple")
        assert count == 3
        assert [row["name"] for row in rows] == ["apple pie"]
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for name in NAMES:
            create_item(ctx, name, Decimal("1.00"))
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        count, rows = master_page(ctx, "item", 1, 2, query="apple")
        assert count == 3
        assert [row["name"] for row in rows] == byte_order(
            ["Apple", "apple", "apple pie"])[1:3]
        count, rows = master_page(ctx, "item", 0, 25)
        assert count == len(NAMES)
        assert [row["name"] for row in rows] == byte_order(NAMES)


def test_held_prefix_lookalike_stays_out_sqlite(tmp_path):
    """An uppercase lookalike never matches the held prefix search."""
    from erpclaw_payments import held
    from erpclaw_payments import tables as t

    engine, cid = ready_books(tmp_path)
    at = datetime(2026, 3, 5, 12, 0, 0, tzinfo=timezone.utc)
    with engine.begin() as conn:
        create_sqlite_schema(conn, [t.provider_state])

    def add(resource, cursor, kind, when):
        body = json.dumps({"kind": kind, "state": held.WAITING,
                           "what": "payment", "invoice": None, "words": "held"}, sort_keys=True)
        with engine.begin() as conn:
            conn.execute(t.provider_state.insert().values(
                id=new_id(), company_id=cid, provider="stripe", resource=resource,
                cursor=cursor, complete_at=when, balance_json=body))

    add(held._resource(held.HELD, "obj-lower"), "obj-lower", held.HELD, at)
    add(held._resource(held.FEE, "obj-fee"), "obj-fee", held.FEE, at + timedelta(minutes=1))
    add("HELD-ABC123", "obj-upper", held.HELD, at + timedelta(minutes=2))
    add("Fee-ABC123", "obj-fee-upper", held.FEE, at + timedelta(minutes=3))

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        assert [row["object"] for row in held.waiting(ctx)] == ["obj-lower", "obj-fee"]
        assert held.held_ids(ctx, "stripe") == ("obj-lower",)
        kept = [row["object"] for row in held._kept(ctx)]
        assert "obj-upper" not in kept and "obj-fee-upper" not in kept
