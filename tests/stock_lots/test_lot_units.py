"""Units on the pair and on returns, the receipt read, and the untracked rest.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_stock import service as stock

from lot_support import DAY, check_ok, make_books, receive_lot, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def _add_units(engine, books):
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO uom (id, company_id, name, category, factor, rounding) "
            "VALUES (:i, :c, 'each', 'count', '1', 2), (:j, :c, 'box', 'count', '1000', 2)"
        ).bindparams(i=new_id(), j=new_id(), c=books["company"]))


def test_pair_with_unit_converts(engine):
    setup_schema(engine)
    books = make_books(engine)
    _add_units(engine, books)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET lot_required_on = 'none' WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    _, out = receive_lot(books, books["jars"], "2", "45.00", lot="U-1", unit="box")
    assert out["lines"][0]["value"] == "90.00"
    rows = out["lines"][0]["card_rows"]
    assert any(r["label"] == "Unit" and "2 box = 2,000 each" in r["value"] or "2000" in r["value"]
               for r in rows)
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        qty, value = stock.on_hand(ctx, books["jars"], books["warehouse"])
        assert qty == Decimal(2000) and value == Decimal("90.00")
    check_ok(books)


def test_unknown_unit_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    with pytest.raises(Refusal) as caught:
        receive_lot(books, books["jars"], "10", "30.00", lot="U-2", unit="crate")
    assert caught.value.code == "unit_unknown"
    assert "crate" in str(caught.value)


def test_return_out_by_lot_and_unit(engine):
    from erpclaw_core import ledger

    setup_schema(engine)
    books = make_books(engine)
    _add_units(engine, books)
    voucher, _ = receive_lot(books, books["jars"], "100", "5.00", lot="R-9")
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("supplier return")
        out = stock.return_out(ctx, "purchase_return", f"pr-{voucher[:4]}", DAY,
                               voucher, 1, "10", trusted=trusted, lot="R-9")
        assert out["cost"] == "50.00"
        ledger.post(ctx, DAY, "purchase_return", f"pr-{voucher[:4]}", [
            ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
            for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        debit=Decimal("50.00"))])
        trusted.verify(ctx)
    check_ok(books)


def test_receipt_read_shows_lot_expiry_unit(engine):
    from sqlalchemy import select

    from erpclaw_stock import goods_receipts as gr
    from erpclaw_stock import tables as t

    setup_schema(engine)
    books = make_books(engine)
    _add_units(engine, books)
    voucher, _ = receive_lot(books, books["jars"], "2", "45.00", lot="G-1",
                             expiry=date(2027, 5, 1), unit="box")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        entry_id = conn.execute(select(t.entry.c.id).where(
            t.entry.c.company_id == books["company"],
            t.entry.c.voucher_id == voucher).limit(1)).scalar_one()
        from erpclaw_stock import service as svc

        assert svc._entry_lot_id(ctx, entry_id) is not None
        unit, uqty = svc._entry_unit(ctx, entry_id)
        assert unit == "box"
    check_ok(books)


def test_no_lot_rest_last(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("pre-mark stock")
        conn.execute(text(
            "UPDATE item SET lot_tracked = false WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
        stock.receive(ctx, f"pre-{new_id()[:6]}", books["jars"], books["warehouse"],
                      "50", "4.00", date(2026, 11, 10), trusted=trusted)
        conn.execute(text(
            "UPDATE item SET lot_tracked = true WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    receive_lot(books, books["jars"], "100", "5.00", lot="N-1", expiry=date(2027, 1, 1))
    from lot_support import sell

    _, out = sell(books, books["jars"], "120")
    rows = out["lines"][0]["card_rows"]
    assert [r["label"] for r in rows] == ["Lot N-1", "No lot"]
    assert [r["figures"][0]["text"] for r in rows] == ["100", "20"]
    check_ok(books)


def test_money_in_jpy_and_kwd(engine):
    for currency, rate, value in (("JPY", "5", "500"), ("KWD", "5.000", "500.000")):
        setup_schema(engine)
        books = make_books(engine, currency=currency)
        _, out = receive_lot(books, books["jars"], "100", rate, lot=f"C-{currency}")
        assert out["lines"][0]["value"] == value
        check_ok(books)
