"""What of a receipt stays on hand: under FIFO its own group, under moving average the
head now capped at what it brought in.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_stock import service as stock

from value_entries_books import (add_value, check_ok, ctx_of, make_books, receive, sell,
                                 send_back)

D = Decimal


def on_hand(books, entry_id):
    with books["engine"].connect() as conn:
        return stock.receipt_on_hand(ctx_of(conn, books), entry_id)


def test_fifo_on_hand_after_sale_and_send_back(engine):
    books = make_books(engine, "fifo")
    voucher, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    assert on_hand(books, entry_id) == D("10")
    sell(books, books["widget"], "4")
    assert on_hand(books, entry_id) == D("6")
    send_back(books, voucher, 1, "2")
    assert on_hand(books, entry_id) == D("4")
    check_ok(books)


def test_average_on_hand_after_sale_and_send_back(engine):
    books = make_books(engine, "moving_average")
    voucher, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    sell(books, books["widget"], "4")
    assert on_hand(books, entry_id) == D("6")
    send_back(books, voucher, 1, "2")
    assert on_hand(books, entry_id) == D("4")
    check_ok(books)


def test_average_on_hand_never_above_received(engine):
    books = make_books(engine, "moving_average")
    _, first = receive(books, books["widget"], "10", "12.00")
    receive(books, books["widget"], "10", "12.00")
    assert on_hand(books, first["entry_ids"][0]) == D("10")
    sell(books, books["widget"], "5")
    assert on_hand(books, first["entry_ids"][0]) == D("10")
    check_ok(books)


def test_on_hand_zero_when_all_sold(engine):
    for method in ("fifo", "moving_average"):
        books = make_books(engine, method)
        _, out = receive(books, books["widget"], "10", "12.00")
        sell(books, books["widget"], "10")
        assert on_hand(books, out["entry_ids"][0]) == D("0")
        check_ok(books)


def test_on_hand_ignores_value_entries(engine):
    for method in ("fifo", "moving_average"):
        books = make_books(engine, method)
        _, out = receive(books, books["widget"], "10", "12.00")
        entry_id = out["entry_ids"][0]
        sell(books, books["widget"], "4")
        add_value(books, [{"entry": entry_id, "value": "36.00"}])
        assert on_hand(books, entry_id) == D("6")
        check_ok(books)
