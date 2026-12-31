"""A lot on a customer return's seam goes back into that lot.

The take-back seams `preview_return` and `return_in` hand the lot to the service. Goods that left from more than one
lot, with none named, are a question that gives each lot and what can still come back; goods that left with no lot
are the lot `no lot`. The service `returnable` says what can still come back of a document line.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select, text

import pytest

from erpclaw_core import ledger
from erpclaw_core.common import Refusal
from erpclaw_stock import ReturnIn, preview_return
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.pass_through import refuse_unfilled
from erpclaw_stock.service import Trusted

from lot_support import DAY, check_ok, ctx_of, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def _entries(books) -> int:
    with books["engine"].connect() as conn:
        return conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()


@pytest.fixture
def sold(engine):
    """Twenty Glass Jars received into lot A-1 at 5.00, and eight of them sold."""
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "20", "5.00", lot="A-1", expiry="2027-03-31")
    voucher, _ = sell(books, books["jars"], "8")
    return books, voucher


@pytest.fixture
def two_lots(engine):
    """Twenty jars in lot A-1 at 5.00 and ten in lot B-2 at 6.00; 25 sold: 20 from A-1, 5 from B-2."""
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "20", "5.00", lot="A-1", expiry="2027-03-31")
    receive_lot(books, books["jars"], "10", "6.00", lot="B-2", expiry="2027-06-30")
    voucher, _ = sell(books, books["jars"], "25")
    return books, voucher


def take_back(books, voucher: str, qty: str, lot: str | None = None, note: str = "cn-1") -> dict:
    """A customer return through the service's trusted path, posted as the credit note would post it."""
    trusted = Trusted("the lot tests' return")
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.return_in(ctx, "sales_credit_note", note, DAY, voucher, 1, qty, trusted=trusted, lot=lot)
        ledger.post(ctx, DAY, "sales_credit_note", note, [
            ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
            for x in out["ledger_lines"]])
        trusted.verify(ctx)
    return out


def _inp(voucher: str, qty: str, lot: str | None = None) -> ReturnIn:
    return ReturnIn(voucher_type="sales_credit_note", voucher="cn-x", posting_date=DAY,
                    original={"voucher": voucher, "line": 1}, qty=qty, lot=lot)


def test_a_lot_on_a_customer_return_goes_back_into_that_lot(sold):
    books, voucher = sold
    with books["engine"].connect() as conn:
        out = preview_return(ctx_of(conn, books), _inp(voucher, "2", "A-1"))
    assert out["cost"] == "10.00"
    assert [row["label"] for row in out["card_rows"]] == ["Lot A-1, expires 31 Mar 2027"]
    before = _entries(books)
    out = take_back(books, voucher, "2", "A-1")
    assert out["cost"] == "10.00"
    assert [row["label"] for row in out["card_rows"]] == ["Lot A-1, expires 31 Mar 2027"]
    assert _entries(books) == before + 1
    check_ok(books)


def test_a_lot_the_line_did_not_leave_from_is_refused_and_writes_nothing(sold):
    books, voucher = sold
    before = _entries(books)
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            preview_return(ctx_of(conn, books), _inp(voucher, "2", "Z-9"))
    assert caught.value.code == "no_original_issue"
    assert _entries(books) == before


def test_a_customer_return_without_a_lot_goes_back_into_its_lot(sold):
    books, voucher = sold
    with books["engine"].connect() as conn:
        out = preview_return(ctx_of(conn, books), _inp(voucher, "2"))
    assert out["cost"] == "10.00"
    assert [row["label"] for row in out["card_rows"]] == ["Lot A-1, expires 31 Mar 2027"]


def test_goods_from_two_lots_ask_for_the_lot_with_what_can_come_back(two_lots):
    books, voucher = two_lots
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            preview_return(ctx_of(conn, books), _inp(voucher, "2"))
    assert caught.value.code == "lot_required"
    assert caught.value.data["choices"] == [{"label": "Lot A-1 (20 can come back)", "ref": "A-1"},
                                            {"label": "Lot B-2 (5 can come back)", "ref": "B-2"}]
    with books["engine"].connect() as conn:
        out = preview_return(ctx_of(conn, books), _inp(voucher, "2", "B-2"))
    assert out["cost"] == "12.00"
    assert [row["label"] for row in out["card_rows"]] == ["Lot B-2, expires 30 Jun 2027"]


def test_returnable_says_what_can_still_come_back_for_each_lot(two_lots):
    books, voucher = two_lots
    take_back(books, voucher, "3", "B-2")
    with books["engine"].connect() as conn:
        out = stock.returnable(ctx_of(conn, books), voucher, 1)
    assert out["item"] == "Glass Jar"
    assert [(r["lot"], r["qty"], r["left"], r["expiry"]) for r in out["rows"]] == [
        ("A-1", "20", "20", "2027-03-31"), ("B-2", "5", "2", "2027-06-30")]
    with books["engine"].connect() as conn:
        assert stock.returnable(ctx_of(conn, books), "no-such-voucher", 1)["rows"] == []


def test_goods_that_left_with_no_lot_have_the_fixed_choice_no_lot(engine):
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    receive_lot(books, widgets, "4", "7.00")  # received before the item was tracked by lot: no lot
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET lot_tracked = true, lot_required_on = 'receipt' "
                          "WHERE company_id = :c AND id = :i").bindparams(c=books["company"], i=widgets))
    receive_lot(books, widgets, "10", "5.00", lot="A-1", expiry="2027-03-31")
    voucher, _ = sell(books, widgets, "12")  # 10 from lot A-1, 2 with no lot
    with books["engine"].connect() as conn:
        with pytest.raises(Refusal) as caught:
            preview_return(ctx_of(conn, books), _inp(voucher, "1"))
        assert caught.value.code == "lot_required"
        assert caught.value.data["choices"] == [{"label": "Lot A-1 (10 can come back)", "ref": "A-1"},
                                                {"label": "No lot (2 can come back)", "ref": "no lot"}]
        out = preview_return(ctx_of(conn, books), _inp(voucher, "1", "no lot"))
        assert out["cost"] == "7.00"
    out = take_back(books, voucher, "1", "no lot")
    assert out["cost"] == "7.00"
    with books["engine"].connect() as conn:
        rows = stock.returnable(ctx_of(conn, books), voucher, 1)["rows"]
    assert [(r.get("lot"), r["left"]) for r in rows] == [("A-1", "10"), (None, "1")]


def test_the_take_back_check_has_no_lot_to_refuse():
    original = {"voucher": "gr-x", "line": 1}
    refuse_unfilled({"original": original, "lot": "A-1", "unit": "box"}, ("lot", "unit"))
    refuse_unfilled({"original": original, "lot": "A-1"}, ())
    refuse_unfilled({"original": original, "lot": ""}, ())
