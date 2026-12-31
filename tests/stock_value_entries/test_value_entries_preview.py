"""The preview writes nothing and binds the heads and the receipt entries.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from sqlalchemy import func, select

from erpclaw_core import ledger
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t

from value_entries_books import (DAY, check_ok, ctx_of, head_of, make_books, receive)


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())

D = Decimal


def test_preview_binds_and_writes_nothing(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    with books["engine"].connect() as conn:
        before_entries = conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()
        before_heads = conn.execute(select(func.count()).select_from(t.head).where(
            t.head.c.company_id == books["company"])).scalar()
        preview = stock.preview_add_value(ctx_of(conn, books), DAY, [
            {"entry": entry_id, "value": "36.00"}])
        after_entries = conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()
        after_heads = conn.execute(select(func.count()).select_from(t.head).where(
            t.head.c.company_id == books["company"])).scalar()
    assert (before_entries, before_heads) == (after_entries, after_heads)
    assert preview["total"] == "36.00"
    assert preview["currency"] == "USD"
    assert preview["ledger_lines"][0]["debit"] == "36.00"
    assert preview["ledger_lines"][0]["credit"] == "0.00"
    assert preview["lines"][0]["account_number"] == "1300"
    assert preview["lines"][0]["debit"] == "36.00"
    head = head_of(books, books["widget"])
    assert sorted(preview["read_set"]) == sorted([
        ("stock_head", head["id"]), ("stock_ledger_entry", entry_id)])
    assert preview["card_rows"]
    check_ok(books)


def test_preview_matches_write(engine):
    books = make_books(engine, "moving_average")
    _, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    with books["engine"].connect() as conn:
        preview = stock.preview_add_value(ctx_of(conn, books), DAY, [
            {"entry": entry_id, "value": "10.00"}])
    from value_entries_books import add_value
    _, written = add_value(books, [{"entry": entry_id, "value": "10.00"}])
    assert preview["ledger_lines"] == written["ledger_lines"]
    assert preview["total"] == written["total"]
    check_ok(books)
