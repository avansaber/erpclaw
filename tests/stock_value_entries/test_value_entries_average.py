"""The value entry under moving average: the head gains the value, the quantity stays,
and the books agree.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from sqlalchemy import select

from erpclaw_stock import tables as t

from value_entries_books import (DAY, add_value, check_ok, head_of, make_books, receive,
                                 receive_internal, sell)


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())

D = Decimal


def test_average_value_raises_head_only(engine):
    books = make_books(engine, "moving_average")
    _, out = receive(books, books["widget"], "10", "12.00")
    sell(books, books["widget"], "4")
    _, val = add_value(books, [{"entry": out["entry_ids"][0], "value": "36.00"}])
    assert val["total"] == "36.00"
    head = head_of(books, books["widget"])
    assert (head["qty"], head["value"]) == (D("6"), D("108.00"))
    with books["engine"].connect() as conn:
        row = dict(conn.execute(select(t.entry).where(
            t.entry.c.id == val["entry_ids"][0])).mappings().one())
    assert row["direction"] == "adj"
    assert row["qty"] == D("0")
    assert row["qty_after"] == D("6")
    assert row["value_after"] == D("108.00")
    check_ok(books)


def test_average_next_sale_takes_raised_value(engine):
    books = make_books(engine, "moving_average")
    _, out = receive(books, books["widget"], "10", "12.00")
    sell(books, books["widget"], "4")
    add_value(books, [{"entry": out["entry_ids"][0], "value": "36.00"}])
    _, sale = sell(books, books["widget"], "2")
    assert sale["lines"] == [{"cost": "36.00", "currency": "USD"}]
    check_ok(books)


def test_average_internal_receipt_takes_value(engine):
    books = make_books(engine, "moving_average")
    _, out = receive_internal(books, books["gizmo"], "5", "40.00")
    add_value(books, [{"entry": out["entry_id"], "value": "66.67"}])
    head = head_of(books, books["gizmo"])
    assert (head["qty"], head["value"]) == (D("5"), D("266.67"))
    check_ok(books)
