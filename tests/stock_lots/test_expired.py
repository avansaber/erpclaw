"""The expired-lot rule with and without the tick, and the no-refusal path.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal

from lot_support import DAY, check_ok, make_books, receive_lot, sell, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_expired_lot_refuses_without_tick(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "50", "5.00", lot="OLD-1", expiry=date(2026, 1, 1))
    receive_lot(books, books["jars"], "50", "5.00", lot="NEW-9", expiry=date(2027, 12, 31))
    with pytest.raises(Refusal) as caught:
        sell(books, books["jars"], "60")
    assert caught.value.code == "expired_lot"
    assert "OLD-1" in str(caught.value)


def test_expired_tick_picks_expired_first(engine):
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "50", "5.00", lot="OLD-1", expiry=date(2026, 1, 1))
    receive_lot(books, books["jars"], "50", "5.00", lot="NEW-9", expiry=date(2027, 12, 31))
    _, out = sell(books, books["jars"], "60", use_expired=True)
    assert out["lines"][0]["cost"] == "300.00"
    rows = out["lines"][0]["card_rows"]
    assert [r["label"] for r in rows] == ["Lot OLD-1", "Lot NEW-9"]
    assert [r["figures"][0]["text"] for r in rows] == ["50", "10"]
    check_ok(books)


def test_move_like_pick_takes_expired_without_refusal(engine):
    from erpclaw_core.common import company_ctx

    from erpclaw_stock import service as stock

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "50", "5.00", lot="OLD-1", expiry=date(2026, 1, 1))
    with books["engine"].begin() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        moves = stock._issue_moves(
            ctx, [{"item": books["jars"], "warehouse": books["warehouse"], "qty": "10"}],
            date(2026, 11, 15), lock=False, sale=False)
        assert len(moves) == 1 and moves[0].lot_number == "OLD-1"


def test_issue_requires_lot_when_marked(engine):
    from sqlalchemy import text

    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET lot_required_on = 'issue' WHERE company_id = :c AND id = :i"
        ).bindparams(c=books["company"], i=books["jars"]))
    receive_lot(books, books["jars"], "10", "5.00", lot="A-1")
    with pytest.raises(Refusal) as caught:
        sell(books, books["jars"], "5")
    assert caught.value.code == "lot_required"
