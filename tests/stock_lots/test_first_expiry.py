"""First expiry picks across two lots, a named lot, and the short-lot refusal.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import service as stock

from lot_support import DAY, check_ok, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_first_expiry_takes_sooner_lot_first(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "100", "5.00", lot="A-77", expiry=date(2027, 6, 30))
    receive_lot(books, books["jars"], "100", "5.00", lot="B-12", expiry=date(2027, 3, 31))
    _, out = sell(books, books["jars"], "120")
    assert out["lines"][0]["cost"] == "600.00"
    rows = out["lines"][0]["card_rows"]
    assert [r["label"] for r in rows] == ["Lot B-12", "Lot A-77"]
    assert [r["figures"][0]["text"] for r in rows] == ["100", "20"]
    assert "B-12" in rows[0]["value"] and "31 Mar 2027" in rows[0]["value"]
    check_ok(books)


def test_named_lot_takes_only_that_lot(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "100", "5.00", lot="A-77", expiry=date(2027, 6, 30))
    receive_lot(books, books["jars"], "100", "5.00", lot="B-12", expiry=date(2027, 3, 31))
    _, out = sell(books, books["jars"], "30", lot="A-77")
    assert out["lines"][0]["cost"] == "150.00"
    rows = out["lines"][0]["card_rows"]
    assert [r["label"] for r in rows] == ["Lot A-77"]
    check_ok(books)


def test_named_lot_short_refuses(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "20", "5.00", lot="A-77")
    with pytest.raises(Refusal) as caught:
        sell(books, books["jars"], "30", lot="A-77")
    assert caught.value.code == "lot_short"
    assert "A-77" in str(caught.value) and "20" in str(caught.value)


def test_untracked_item_has_no_card_rows(engine):
    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        from erpclaw_core.common import company_ctx

        ctx = company_ctx(conn, company_id=books["company"])
        trusted = stock.Trusted("plain receipt")
        stock.receive(ctx, f"r-{books['company'][:4]}", books["widgets"], books["warehouse"],
                      "10", "12.00", DAY, trusted=trusted)
    _, out = sell(books, books["widgets"], "5")
    assert "card_rows" not in out["lines"][0]
    check_ok(books)
