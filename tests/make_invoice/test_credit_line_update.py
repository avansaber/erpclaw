"""Books from before a credit note could take back a line with no item read the same after the update: the new
columns of the credit line and of the refund part are empty, and every other row is untouched. PostgreSQL runs
the migration; the SQLite books are built whole from the tables and copy their rows, so they hold the new columns
empty as well."""
from __future__ import annotations

import importlib.util
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import MetaData, inspect, select, text

from conftest import drop_everything
from erpclaw_core import backup_reflect as br
from erpclaw_core.migrate import CORE_TABLES, applied_revisions, upgrade
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as t

from make_books import Books, books, play  # books: the fixture

D = Decimal
_SUPPORT = importlib.util.spec_from_file_location(
    "credit_update_backup_support", Path(__file__).resolve().parents[1] / "backup" / "backup_support.py")
support = importlib.util.module_from_spec(_SUPPORT)
_SUPPORT.loader.exec_module(support)
SEEDED = ("alembic_version", "currency")  # the migrations write these
NEW_LINE_COLUMNS = ("account_id", "note", "deposit_invoice_id")


@pytest.fixture
def sold(books: Books, monkeypatch):
    books.customer("Hooli", "payables@hooli.example")
    books.item("Mug", "10.00")
    books.income_account("4300", "Postage Income")
    books.opening_account()
    books.plant(monkeypatch)
    for _ in range(2):
        _, out = books.make([{"customer_id": books.ids["Hooli"], "lines": [
            {"item_id": books.ids["Mug"], "quantity": "2"}]}])
        assert out.status == "committed", out.text
    play(books.engine, books.owner, "create_credit_note",
         {"invoice": "INV-2026-00001", "items": [{"item": "Mug", "quantity": "1"}]}, None, monkeypatch)
    play(books.engine, books.owner, "record_payment",
         {"invoice": "INV-2026-00002", "amount": "20.00"}, None, monkeypatch)
    books.customer("Ivy", "ivy@example.com")  # money ahead with no invoice to take it, and a part of it back
    play(books.engine, books.owner, "record_payment", {"customer": "Ivy", "amount": "30.00"}, None, monkeypatch)
    play(books.engine, books.owner, "refund_customer", {"customer": "Ivy", "amount": "5.00"}, None, monkeypatch)
    return books


def _as_old_books(engine) -> None:
    """The books' rows in a schema made with sales at its revision before this update and every other branch at its
    head, each table by the older schema's own columns."""
    with engine.connect() as conn:
        held = br.classify(applied_revisions(conn)).plugins
    source = support.snapshot(engine)
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn)
        for name in REGISTRY.order:
            if name in held:
                upgrade(conn, "sales_0023" if name == "sales" else f"{name}@head")
        schema = MetaData()
        schema.reflect(conn)
        apps = [tb for tb in schema.sorted_tables if tb.name not in CORE_TABLES and tb.name != "alembic_version"]
        for tb in apps:
            conn.exec_driver_sql(f'ALTER TABLE "{tb.name}" DISABLE TRIGGER USER')
        for tb in schema.sorted_tables:
            if tb.name in SEEDED:
                continue
            key = [c.name for c in tb.primary_key.columns]
            there = {tuple(row) for row in conn.execute(select(*tb.primary_key.columns))}
            rows = [{c.name: r[c.name] for c in tb.columns} for r in source[tb.name]
                    if tuple(r[k] for k in key) not in there]
            if tb.name == "stock_layer":  # a FIFO root layer names itself as its group
                rows.sort(key=lambda r: (r["group_id"] != r["id"], r["id"]))
            elif rows:
                rows = support.bk._restore_order(tb, rows)
            for row in rows:
                conn.execute(tb.insert().values(**row))
        for tb in apps:
            conn.exec_driver_sql(f'ALTER TABLE "{tb.name}" ENABLE TRIGGER USER')


@pytest.mark.postgres_only("migration history")
def test_old_rows_read_the_same_after_the_update(sold: Books, monkeypatch):
    before = support.snapshot(sold.engine)
    assert before["sales_refund_allocation"] and before["sales_credit_note_line"], "the books hold both kinds of row"
    _as_old_books(sold.engine)
    with sold.engine.connect() as conn:
        assert {c["name"] for c in inspect(conn).get_columns("sales_credit_note_line")}.isdisjoint(NEW_LINE_COLUMNS)
        assert "invoice_id" not in {c["name"] for c in inspect(conn).get_columns("sales_refund_allocation")}
    with sold.engine.begin() as conn:
        upgrade(conn, "sales@head")
    after = support.snapshot(sold.engine)
    for name, rows in before.items():  # the snapshot before holds the new columns empty, as the update leaves them
        if name != "alembic_version":
            assert after[name] == rows, name
    assert all(r[c] is None for r in after["sales_credit_note_line"] for c in NEW_LINE_COLUMNS)
    assert all(r["invoice_id"] is None for r in after["sales_refund_allocation"])
    # the books go on: a line with no item goes back now, beside the old credit line
    sold.make([{"customer_id": sold.ids["Hooli"], "lines": [
        {"account_id": sold.ids["4300 Postage Income"], "amount": "5.00", "note": "Shipping"}]}])
    play(sold.engine, sold.owner, "create_credit_note",
         {"invoice": "INV-2026-00003", "items": [{"text": "Shipping", "amount": "3.75"}]}, None, monkeypatch)
    assert sold.invoice("INV-2026-00003")["outstanding"] == D("1.25")
    assert sold.invoice("INV-2026-00001")["outstanding"] == D("10.00")


def test_old_credit_lines_hold_the_new_columns_empty(sold: Books):
    with sold.engine.connect() as conn:
        rows = conn.execute(select(t.credit_note_line)).mappings().all()
        refunds = conn.execute(select(t.refund_allocation)).mappings().all()
    assert rows and refunds
    assert all(r["item_id"] is not None and all(r[c] is None for c in NEW_LINE_COLUMNS) for r in rows)
    assert all(r["invoice_id"] is None for r in refunds)
