"""Costing with lots: FIFO by lot, moving average, returns, reversals, picks.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_stock import service as stock

from lot_support import DAY, check_ok, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_fifo_by_lot_named_cost(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "100", "5.00", lot="A")
    receive_lot(books, books["jars"], "100", "6.00", lot="B")
    _, out = sell(books, books["jars"], "10", lot="B")
    assert out["lines"][0]["cost"] == "60.00"
    check_ok(books)


def test_moving_average_splits_lots(engine):
    setup_schema(engine)
    books = make_books(engine, method="moving_average")
    receive_lot(books, books["jars"], "100", "5.00", lot="A")
    receive_lot(books, books["jars"], "100", "6.00", lot="B")
    _, out = sell(books, books["jars"], "100")
    assert out["lines"][0]["cost"] == "550.00"
    rows = out["lines"][0]["card_rows"]
    assert len(rows) == 1  # first-expiry order takes one lot fully here
    check_ok(books)


def test_return_into_its_lot(engine):
    from erpclaw_core import ledger

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "100", "5.00", lot="A-77")
    voucher, _ = sell(books, books["jars"], "20", lot="A-77")
    trusted = stock.Trusted("return test")
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        out = stock.return_in(ctx, "sales_credit_note", f"cn-{voucher[:4]}", DAY,
                              voucher, 1, "5", trusted=trusted, lot="A-77")
        assert out["cost"] == "25.00"
        ledger.post(ctx, DAY, "sales_credit_note", f"cn-{voucher[:4]}", [
            ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
            for x in out["ledger_lines"]])
        trusted.verify(ctx)
    check_ok(books)


def test_return_needs_lot_when_many(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "100", "5.00", lot="A", expiry=date(2027, 1, 1))
    receive_lot(books, books["jars"], "100", "5.00", lot="B", expiry=date(2027, 6, 1))
    voucher, _ = sell(books, books["jars"], "120")
    with pytest.raises(Refusal) as caught:
        with books["engine"].begin() as conn:
            ctx = company_ctx(conn, company_id=books["company"])
            stock.preview_return(ctx, DAY, voucher, 1, "5")
    assert caught.value.code == "lot_required"


def test_reversal_keeps_lots(engine):
    from erpclaw_core import ledger

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "50", "5.00", lot="R-1")
    voucher, _ = sell(books, books["jars"], "10", lot="R-1")
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("reversal keeps lots")
        stock.reverse_movements(ctx, "sales_invoice", voucher, DAY,
                                "sales_invoice_reversal", f"{voucher}-rev", trusted=trusted)
        posting = ledger.posting_for_voucher(ctx, "sales_invoice", voucher)
        ledger.reverse(ctx, posting["id"], DAY)
        trusted.verify(ctx)
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        from erpclaw_stock import lots as lotmod

        hands = lotmod.lots_on_hand(ctx, books["jars"], books["warehouse"])
        assert sum((h.qty for h in hands), Decimal(0)) == Decimal(50)
    check_ok(books)


def test_choose_warehouse_by_lot(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        from erpclaw_core.common import company_ctx as cc

        ctx = cc(conn, company_id=books["company"])
        second = stock.create_warehouse(ctx, "Second")
    receive_lot(books, books["jars"], "100", "5.00", lot="W-1")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        out = stock.choose_warehouse(ctx, books["jars"], "10", lot="W-1")
        assert out["chosen"]["warehouse"] == books["warehouse"]
        out2 = stock.choose_warehouse(ctx, books["jars"], "200", lot="W-1")
        assert "short" in out2
    check_ok(books)
