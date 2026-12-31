"""Lot refusals on every seam, the warning in the receipt, and the receipt read.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_stock import service as stock

from lot_support import DAY, check_ok, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_issue_with_lot_on_untracked_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("plain receipt")
        stock.receive(ctx, f"r-{new_id()[:6]}", books["widgets"], books["warehouse"],
                      "10", "12.00", DAY, trusted=trusted)
    with pytest.raises(Refusal) as caught:
        sell(books, books["widgets"], "5", lot="Z-9")
    assert caught.value.code == "lot_not_tracked"
    assert "Widget" in str(caught.value)


def test_choose_warehouse_with_lot_on_untracked_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        with pytest.raises(Refusal) as caught:
            stock.choose_warehouse(ctx, books["widgets"], "1", lot="Z-9")
    assert caught.value.code == "lot_not_tracked"


def test_issue_requires_lot_when_marked_both(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET lot_required_on = 'both' WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    receive_lot(books, books["jars"], "10", "5.00", lot="A-1")
    with pytest.raises(Refusal) as caught:
        sell(books, books["jars"], "5")
    assert caught.value.code == "lot_required"
    assert "Glass Jar" in str(caught.value)


def test_return_out_with_unit_converts(engine):
    from erpclaw_core import ledger

    setup_schema(engine)
    books = make_books(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO uom (id, company_id, name, category, factor, rounding) "
            "VALUES (:i, :c, 'each', 'count', '1', 2), (:j, :c, 'box', 'count', '1000', 2)"
        ).bindparams(i=new_id(), j=new_id(), c=books["company"]))
    voucher, _ = receive_lot(books, books["jars"], "2", "45.00", lot="R-U", unit="box")
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("supplier return in boxes")
        out = stock.return_out(ctx, "purchase_return", f"pr-{voucher[:4]}", DAY,
                               voucher, 1, "1", trusted=trusted, lot="R-U", unit="box")
        assert out["cost"] == "45.00"
        assert out["receipt_cost"] == "45.00"
        labels = [r["label"] for r in out.get("card_rows", [])]
        assert "Lot R-U" in labels and "Unit" in labels
        ledger.post(ctx, DAY, "purchase_return", f"pr-{voucher[:4]}", [
            ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
            for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        debit=Decimal("45.00"))])
        trusted.verify(ctx)
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        qty, _ = stock.on_hand(ctx, books["jars"], books["warehouse"])
        assert qty == Decimal(1000)
    check_ok(books)


def test_receipt_line_read_shows_lot_expiry_unit(engine):
    from sqlalchemy import select

    from erpclaw_stock import goods_receipts as gr
    from erpclaw_stock import tables as t

    setup_schema(engine)
    books = make_books(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO uom (id, company_id, name, category, factor, rounding) "
            "VALUES (:i, :c, 'each', 'count', '1', 2), (:j, :c, 'box', 'count', '1000', 2)"
        ).bindparams(i=new_id(), j=new_id(), c=books["company"]))
    voucher, _ = receive_lot(books, books["jars"], "2", "45.00", lot="G-1",
                             expiry=date(2027, 5, 1), unit="box")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        row = conn.execute(select(t.entry).where(
            t.entry.c.company_id == books["company"],
            t.entry.c.voucher_id == voucher).limit(1)).mappings().one()
        shown = gr._line(ctx, dict(row))
        assert shown["lot"] == "G-1"
        assert shown["expiry"] == "2027-05-01"
        assert shown["unit"] == "box"
    check_ok(books)


def test_min_shelf_warning_surfaces_and_posts(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET min_shelf_life_days = 30 WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        preview = stock.preview_receive(ctx, DAY, [{
            "item": books["jars"], "warehouse": books["warehouse"],
            "qty": "5", "rate": "5.00", "lot": "W-1", "expiry": date(2026, 11, 20)}])
        assert preview.get("warnings") and "W-1" in preview["warnings"][0]
    _, out = receive_lot(books, books["jars"], "5", "5.00", lot="W-1",
                         expiry=date(2026, 11, 20))
    assert out["lines"][0]["value"] == "25.00"
    assert out.get("warnings") and "W-1" in out["warnings"][0]
    check_ok(books)


def test_preview_inserts_no_lot(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        stock.preview_receive(ctx, DAY, [{
            "item": books["jars"], "warehouse": books["warehouse"],
            "qty": "5", "rate": "5.00", "lot": "P-1"}])
        assert lotmod.find_lot_or_none(ctx, books["jars"], "P-1") is None
