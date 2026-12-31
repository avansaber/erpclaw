"""Marks, defaults, shelf lives and the expiry-mismatch refusal.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal, company_ctx

from lot_support import DAY, make_books, receive_lot, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_lot_on_untracked_item_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    lot_no = "X" + "-" + "1"
    with pytest.raises(Refusal) as caught:
        receive_lot(books, books["widgets"], "1", "12.00", lot=lot_no)
    assert caught.value.code == "lot_not_tracked"
    assert "Widget" in str(caught.value) and lot_no in str(caught.value)


def test_expiry_without_lot_on_untracked_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    with pytest.raises(Refusal) as caught:
        receive_lot(books, books["widgets"], "1", "12.00", expiry=date(2027, 1, 1))
    assert caught.value.code == "lot_not_tracked"


def test_receipt_without_lot_refuses_when_required(engine):
    setup_schema(engine)
    books = make_books(engine)
    with pytest.raises(Refusal) as caught:
        receive_lot(books, books["jars"], "10", "5.00")
    assert caught.value.code == "lot_required"
    assert "Glass Jar" in str(caught.value)


def test_default_number_and_shelf_expiry(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET lot_required_on = 'none', shelf_life_days = 365 "
            "WHERE company_id = :c AND id = :i").bindparams(c=books["company"], i=books["jars"]))
    _, out = receive_lot(books, books["jars"], "10", "5.00")
    rows = out["lines"][0]["card_rows"]
    assert rows and rows[0]["label"].startswith("Lot LOT-")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        found = lotmod.find_lot(ctx, books["jars"], rows[0]["label"].removeprefix("Lot "))
        assert found is not None
        assert found["expiry_date"] == date(2027, 11, 15)


def test_min_shelf_warning_but_posts(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET min_shelf_life_days = 30 WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        marks = lotmod.item_marks(ctx, books["jars"])
        res = lotmod.resolve_receipt_lot(
            ctx, books["jars"], "Glass Jar", marks, "S-1", date(2026, 11, 20), DAY, take_number=False)
        assert res.warning is not None and "S-1" in res.warning
    _, out = receive_lot(books, books["jars"], "5", "5.00", lot="S-1", expiry=date(2026, 11, 20))
    assert out["lines"][0]["value"] == "25.00"


def test_existing_lot_keeps_expiry(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "10", "5.00", lot="A-77", expiry=date(2027, 6, 30))
    with pytest.raises(Refusal) as caught:
        receive_lot(books, books["jars"], "5", "5.00", lot="a-77 ", expiry=date(2027, 7, 1))
    assert caught.value.code == "lot_expiry_differs"
