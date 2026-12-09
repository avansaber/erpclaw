"""What of a receipt stays on hand: the head now handed to every receipt line, newest
first, each taking no more than it brought in, and under FIFO no more than its own group.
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
    assert on_hand(books, first["entry_ids"][0]) == D("5")
    check_ok(books)


def test_one_receipt_reads_as_all_receipts(engine):
    for method in ("fifo", "moving_average"):
        books = make_books(engine, method)
        _, older = receive(books, books["widget"], "10", "12.00")
        _, newer = receive(books, books["widget"], "10", "12.00")
        sell(books, books["widget"], "5")
        ids = [older["entry_ids"][0], newer["entry_ids"][0]]
        with books["engine"].connect() as conn:
            together = stock.receipts_on_hand(ctx_of(conn, books), ids)
        assert together == {ids[0]: D("5"), ids[1]: D("10")}, method
        assert [on_hand(books, entry_id) for entry_id in ids] == [D("5"), D("10")], method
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
