"""Each refusal of the value entry, and nothing written when a line is refused.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.service import Trusted

from value_entries_books import (DAY, add_value, check_ok, ctx_of, entry_of, make_books,
                                 receive, sell)


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())

D = Decimal


def count_entries(books):
    with books["engine"].connect() as conn:
        return conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()


def test_unknown_entry_is_refused(engine):
    books = make_books(engine, "fifo")
    receive(books, books["widget"], "10", "12.00")
    before = count_entries(books)
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": new_id(), "value": "10.00"}])
    assert caught.value.code == "no_original_receipt"
    assert count_entries(books) == before


def test_issue_entry_is_not_a_receipt(engine):
    books = make_books(engine, "fifo")
    receive(books, books["widget"], "10", "12.00")
    sale_voucher, _ = sell(books, books["widget"], "4")
    issue_id = entry_of(books, sale_voucher, 1)["id"]
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": issue_id, "value": "10.00"}])
    assert caught.value.code == "no_original_receipt"
    check_ok(books)


def test_return_entry_is_not_a_receipt(engine):
    books = make_books(engine, "fifo")
    receive(books, books["widget"], "10", "12.00")
    sale_voucher, _ = sell(books, books["widget"], "4")
    trusted = Trusted("the value tests' return")
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.return_in(ctx, "sales_credit_note", "cn-1", DAY, sale_voucher, 1, "2",
                              trusted=trusted)
        ledger.post(ctx, DAY, "sales_credit_note", "cn-1", [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]])
        trusted.verify(ctx)
    ret_id = entry_of(books, "cn-1", 1)["id"]
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": ret_id, "value": "10.00"}])
    assert caught.value.code == "no_original_receipt"
    check_ok(books)


def test_value_entry_is_not_a_receipt(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    _, val = add_value(books, [{"entry": out["entry_ids"][0], "value": "10.00"}])
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": val["entry_ids"][0], "value": "5.00"}])
    assert caught.value.code == "no_original_receipt"
    check_ok(books)


def test_opening_count_and_write_off_are_not_receipts(engine):
    for voucher_type in ("stock_opening", "stock_count", "stock_write_off"):
        books = make_books(engine, "fifo")
        entry_id = new_id()
        with books["engine"].begin() as conn:
            ctx = ctx_of(conn, books)
            ctx.conn.execute(t.entry.insert().values(
                id=entry_id, company_id=books["company"], item_id=books["widget"],
                warehouse_id=books["warehouse"], currency="USD", posting_date=DAY, seq=1,
                direction="in", qty="10", value=D("120.00"), qty_after="10",
                value_after=D("120.00"), voucher_type=voucher_type, voucher_id=new_id(),
                line_no=1, against_entry_id=None, reverses_entry_id=None, created_at=now()))
        with books["engine"].connect() as conn:
            with pytest.raises(Refusal) as caught:
                stock.preview_add_value(ctx_of(conn, books), DAY, [
                    {"entry": entry_id, "value": "10.00"}])
        assert caught.value.code == "no_original_receipt"


def test_reversed_receipt_is_refused(engine):
    books = make_books(engine, "fifo")
    voucher, out = receive(books, books["widget"], "10", "12.00")
    trusted = Trusted("the value tests' reversal")
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        stock.reverse_movements(ctx, "purchase_receipt", voucher, DAY,
                                "purchase_receipt_reversal", f"{voucher}-rev", trusted=trusted)
        posting = ledger.posting_for_voucher(ctx, "purchase_receipt", voucher)
        ledger.reverse(ctx, posting["id"], DAY)
        trusted.verify(ctx)
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": out["entry_ids"][0], "value": "10.00"}])
    assert caught.value.code == "receipt_reversed"


def test_bad_values_are_refused(engine):
    books = make_books(engine, "fifo")
    _, out = receive(books, books["widget"], "10", "12.00")
    entry_id = out["entry_ids"][0]
    before = count_entries(books)
    for bad in ("0", "0.00", "-1", "-5.00", "abc", "", None):
        with books["engine"].connect() as conn:
            with pytest.raises(Refusal) as caught:
                stock.preview_add_value(ctx_of(conn, books), DAY, [
                    {"entry": entry_id, "value": bad}])
        assert caught.value.code == "bad_amount", bad
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [])
    assert caught.value.code == "bad_amount"
    assert count_entries(books) == before
    check_ok(books)


def test_unsupported_method_is_refused(engine):
    books = make_books(engine, "fifo")
    spare = new_id()
    entry_id = new_id()
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        conn.execute(m.item.insert().values(
            id=spare, company_id=books["company"], name="Spare", unit="each",
            standard_rate="1", kind="stock"))
        ctx.conn.execute(t.entry.insert().values(
            id=entry_id, company_id=books["company"], item_id=spare,
            warehouse_id=books["warehouse"], currency="USD", posting_date=DAY, seq=1,
            direction="in", qty="10", value=D("10.00"), qty_after="10",
            value_after=D("10.00"), voucher_type="purchase_receipt", voucher_id=new_id(),
            line_no=1, against_entry_id=None, reverses_entry_id=None, created_at=now()))
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_add_value(ctx_of(conn, books), DAY, [
                {"entry": entry_id, "value": "5.00"}])
    assert caught.value.code == "cost_method_unsupported"
