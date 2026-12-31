"""A lot gives the supplier at most what it holds.

Lot A came in with 5 and 3 of it were sold; lot B holds 10 more. The warehouse holds 12, so the old checks let 5 go
back out of lot A: average cost let lot A fall below zero, so the lots no longer matched the stock, and FIFO stopped
on an internal error. Now the return is refused with the quantity that lot A holds, under both methods, and writes
nothing. What lot A holds can go back.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import ledger
from erpclaw_core.common import Refusal
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t

from lot_support import DAY, check_ok, ctx_of, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def _books(engine, method):
    setup_schema(engine)
    books = make_books(engine, method=method)
    voucher, _ = receive_lot(books, books["jars"], "5", "4.00", lot="A")
    receive_lot(books, books["jars"], "10", "6.00", lot="B")
    sell(books, books["jars"], "3", lot="A")
    return books, voucher


def _entries(books) -> int:
    with books["engine"].connect() as conn:
        return conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()


def _give_back(books, voucher, qty):
    trusted = stock.Trusted("supplier return")
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.return_out(ctx, "purchase_return", f"pr-{voucher[:4]}", DAY, voucher, 1, qty,
                               trusted=trusted, lot="A")
        ledger.post(ctx, DAY, "purchase_return", f"pr-{voucher[:4]}", [
            ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
            for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        debit=sum((Decimal(x["credit"]) - Decimal(x["debit"]) for x in out["ledger_lines"]),
                                  Decimal(0)))])
        trusted.verify(ctx)
    return out


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_lot_gives_the_supplier_no_more_than_it_holds(engine, method):
    books, voucher = _books(engine, method)
    before = _entries(books)
    with pytest.raises(Refusal) as caught:
        with books["engine"].begin() as conn:
            stock.preview_return_out(ctx_of(conn, books), DAY, voucher, 1, "5", lot="A")
    assert caught.value.code == "lot_short"
    assert caught.value.data == {"lot": "A", "on_hand": "2"}
    assert str(caught.value) == "Lot A of Glass Jar holds 2 in Main Warehouse, less than 5."
    with pytest.raises(Refusal) as again:
        _give_back(books, voucher, "5")
    assert again.value.code == "lot_short"
    assert _entries(books) == before
    check_ok(books)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_what_a_lot_holds_can_go_back(engine, method):
    books, voucher = _books(engine, method)
    out = _give_back(books, voucher, "2")
    assert out["cost"] == "8.00"
    check_ok(books)
