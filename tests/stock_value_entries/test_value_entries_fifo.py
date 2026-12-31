"""The value entry under FIFO: the head and the receipt group gain the value, the next
sale takes it, and the books agree.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from sqlalchemy import select

from erpclaw_stock import tables as t

from value_entries_books import (DAY, add_value, check_ok, groups_of, head_of, make_books,
                                 receive, receive_internal, sell)


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())

D = Decimal


def test_fifo_value_raises_head_and_group(engine):
    books = make_books(engine, "fifo")
    voucher, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    sell(books, books["widget"], "4")
    _, val = add_value(books, [{"entry": entry_id, "value": "36.00"}])
    assert val["total"] == "36.00"
    assert val["ledger_lines"][0]["debit"] == "36.00"
    head = head_of(books, books["widget"])
    assert (head["qty"], head["value"]) == (D("6"), D("108.00"))
    groups = groups_of(books, books["widget"])
    assert [(g.qty, g.value) for g in groups] == [(D("6"), D("108.00"))]
    with books["engine"].connect() as conn:
        row = dict(conn.execute(select(t.entry).where(
            t.entry.c.id == val["entry_ids"][0])).mappings().one())
    assert row["direction"] == "adj"
    assert row["qty"] == D("0")
    assert row["value"] == D("36.00")
    assert row["against_entry_id"] == entry_id
    assert row["qty_after"] == D("6")
    assert row["value_after"] == D("108.00")
    assert row["seq"] == 3
    check_ok(books)


def test_fifo_next_sale_takes_raised_value(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    sell(books, books["widget"], "4")
    add_value(books, [{"entry": out["entry_ids"][0], "value": "36.00"}])
    _, sale = sell(books, books["widget"], "2")
    assert sale["lines"] == [{"cost": "36.00", "currency": "USD"}]
    head = head_of(books, books["widget"])
    assert (head["qty"], head["value"]) == (D("4"), D("72.00"))
    check_ok(books)


def test_fifo_internal_receipt_takes_value(engine):
    books = make_books(engine, "fifo")
    _, out = receive_internal(books, books["widget"], "10", "12.00")
    add_value(books, [{"entry": out["entry_id"], "value": "10.00"}])
    head = head_of(books, books["widget"])
    assert (head["qty"], head["value"]) == (D("10"), D("130.00"))
    check_ok(books)


def test_fifo_two_lines_one_call(engine):
    books = make_books(engine, "fifo")
    _, first = receive(books, books["widget"], "10", "12.00")
    _, second = receive(books, books["gizmo"], "5", "40.00")
    _, val = add_value(books, [
        {"entry": first["entry_ids"][0], "value": "33.33"},
        {"entry": second["entry_ids"][0], "value": "66.67"},
    ])
    assert val["total"] == "100.00"
    assert head_of(books, books["widget"])["value"] == D("153.33")
    assert head_of(books, books["gizmo"])["value"] == D("266.67")
    check_ok(books)
