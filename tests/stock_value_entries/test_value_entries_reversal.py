"""A value entry is never an issue and never a receipt: the return paths refuse it as
their original, and a receipt with a later value entry is no longer the latest.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import service as stock

from value_entries_books import (DAY, add_value, check_ok, ctx_of, make_books, receive,
                                 sell)


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on LATER: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", LATER.isoformat())

LATER = date(2026, 11, 16)


def test_return_paths_refuse_value_entry(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    value_voucher, val = add_value(books, [{"entry": out["entry_ids"][0], "value": "10.00"}])
    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        with pytest.raises(Refusal) as caught:
            stock.original_issue(ctx, value_voucher, 1)
        assert caught.value.code == "no_original_issue"
        with pytest.raises(Refusal) as caught:
            stock.original_receipt(ctx, value_voucher, 1)
        assert caught.value.code == "no_original_receipt"
        with pytest.raises(Refusal) as caught:
            stock.preview_return(ctx, LATER, value_voucher, 1, "1")
        assert caught.value.code == "no_original_issue"
        with pytest.raises(Refusal) as caught:
            stock.preview_return_out(ctx, LATER, value_voucher, 1, "1")
        assert caught.value.code == "no_original_receipt"
    check_ok(books)


def test_receipt_with_later_value_is_not_latest(engine):
    books = make_books(engine, "fifo")
    voucher, out = receive(books, books["widget"], "10", "12.00")
    add_value(books, [{"entry": out["entry_ids"][0], "value": "10.00"}], when=LATER)
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_reverse(ctx_of(conn, books), "purchase_receipt", voucher, LATER)
    assert caught.value.code == "not_latest"
    check_ok(books)


def test_sale_after_value_still_returns(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    sell(books, books["widget"], "4")
    add_value(books, [{"entry": out["entry_ids"][0], "value": "36.00"}])
    sale_voucher, _ = sell(books, books["widget"], "2")
    with books["engine"].connect() as conn:
        found = stock.original_issue(ctx_of(conn, books), sale_voucher, 1)
    assert found["direction"] == "out"
    check_ok(books)
