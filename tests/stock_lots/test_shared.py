"""The shared lot lookups, the lot row maker, and the heads and live-entry readers.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal, company_ctx, new_id

from lot_support import DAY, make_books, receive_lot, setup_schema


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def test_find_lot_returns_trimmed_casefolded(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "10", "5.00", lot="SH-1")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        found = lotmod.find_lot(ctx, books["jars"], "  sh-1 ")
        assert found["number"] == "SH-1"


def test_find_lot_unknown_carries_choices(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "10", "5.00", lot="SH-1")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        with pytest.raises(Refusal) as caught:
            lotmod.find_lot(ctx, books["jars"], "SH-9")
        assert caught.value.code == "lot_unknown"
        assert "Glass Jar" in str(caught.value)
        refs = [c["ref"] for c in caught.value.data.get("choices", [])]
        assert "SH-1" in refs


def test_find_lot_in_books_ambiguous_across_items(engine):
    from erpclaw_stock import lots as lotmod

    setup_schema(engine)
    books = make_books(engine)
    with books["engine"].begin() as conn:
        conn.execute(text(
            "UPDATE item SET lot_tracked = true, lot_required_on = 'none' "
            "WHERE company_id = :c AND id = :i").bindparams(c=books["company"], i=books["widgets"]))
    receive_lot(books, books["jars"], "10", "5.00", lot="SHARED-1")
    receive_lot(books, books["widgets"], "4", "12.00", lot="SHARED-1")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        with pytest.raises(Refusal) as caught:
            lotmod.find_lot_in_books(ctx, "shared-1")
        assert caught.value.code == "lot_ambiguous"
        labels = [c["label"] for c in caught.value.data.get("choices", [])]
        assert "Glass Jar" in labels and "Widget" in labels
        one = lotmod.find_lot_in_books(ctx, "SHARED-1", item_id=books["jars"])
        assert one["number"] == "SHARED-1"
        with pytest.raises(Refusal) as missing:
            lotmod.find_lot_in_books(ctx, "SHARED-9")
        assert missing.value.code == "lot_unknown"


def test_lot_row_matches_card_rows(engine):
    from erpclaw_stock import lots as lotmod

    one = lotmod.lot_row("B-12", "100", "each", date(2027, 3, 31))
    assert one["label"] == "Lot B-12"
    assert one["value"] == "100 each from lot B-12, expiring 31 Mar 2027"
    assert one["figures"] == [{"text": "100", "kind": "quantity"}]
    plain = lotmod.lot_row("A-77", "20", "each", None)
    assert plain["value"] == "20 each from lot A-77, no expiry date"
    rows = lotmod.lot_card_rows(
        [lotmod.Pick("id-1", "B-12", date(2027, 3, 31), Decimal(100))],
        "each")
    assert rows == [one]


def test_live_entries_drops_reversed_and_mirrors():
    from erpclaw_stock import service as stock

    entries = [
        {"id": "a", "reverses_entry_id": None},
        {"id": "b", "reverses_entry_id": None},
        {"id": "c", "reverses_entry_id": "b"},
    ]
    live = stock.live_entries(entries)
    assert [e["id"] for e in live] == ["a"]


def test_stock_heads_reads_pairs(engine):
    from erpclaw_stock import service as stock

    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "10", "5.00", lot="HD-1")
    with books["engine"].connect() as conn:
        ctx = company_ctx(conn, company_id=books["company"])
        all_heads = stock.stock_heads(ctx)
        assert len(all_heads) == 1
        assert all_heads[0]["qty"] == 10
        by_item = stock.stock_heads(ctx, item_id=books["jars"])
        assert len(by_item) == 1
        by_wh = stock.stock_heads(ctx, warehouse_id=books["warehouse"])
        assert len(by_wh) == 1
        none = stock.stock_heads(ctx, item_id=new_id())
        assert none == []
