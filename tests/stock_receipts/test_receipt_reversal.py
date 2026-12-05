"""A goods receipt with lots or serials reverses by mirroring its entries: one line
may write several entries under one line number, and the reversal needs no
change for lots, serials and units."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def test_receipt_with_lots_reversed(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Glass Jar", price="5.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Glass Jar", lot_tracked=True, lot_required_on="receipt")
    card, posted = books.play(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"item": "Glass Jar", "quantity": "100", "rate": "5.00", "lot": "A-77"}]})
    assert posted["data"]["number"] == "GR-2026-00001"
    card = door.act(eng, "reverse_goods_received", {"delivery": "GR-2026-00001"}, owner)
    assert card["kind"] == "card", card
    found = books.rows(card)
    assert found["Total reversed"]["amounts"] == ["500.00"]
    undone = door.approve(eng, card["card_id"], card["digest"], owner)
    assert undone["kind"] == "posted", undone
    entries = books.entry_rows(eng)
    assert len(entries) == 2
    first, mirror = entries
    assert (first["direction"], mirror["direction"]) == ("in", "out")
    assert mirror["reverses_entry_id"] == first["id"]
    assert mirror["qty"] == first["qty"] and mirror["value"] == first["value"]
    assert mirror["line_no"] == first["line_no"] == 1
    assert str(first["qty"]) == "100" and str(first["value"]) == "500.00"
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "0" and str(heads[0]["value"]) == "0.00"
        from erpclaw_core.common import company_ctx
        from erpclaw_stock import service as stock
        assert stock.verify_stock(company_ctx(conn)) == []


def test_receipt_with_serials_reversed_and_received_again(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Pump", price="180.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Pump", serial_tracked=True)
    fields = {"supplier": books.SUPPLIER, "settlement": "still_owed",
              "warehouse": books.WAREHOUSE,
              "lines": [{"item": "Pump", "quantity": "3", "rate": "180.00",
                         "first_serial": "P-101", "serial_count": 3}]}
    card, posted = books.play(eng, owner, fields)
    assert posted["data"]["number"] == "GR-2026-00001"
    card = door.act(eng, "reverse_goods_received", {"delivery": "GR-2026-00001"}, owner)
    assert card["kind"] == "card", card
    undone = door.approve(eng, card["card_id"], card["digest"], owner)
    assert undone["kind"] == "posted", undone
    entries = books.entry_rows(eng)
    assert len(entries) == 6
    assert [row["direction"] for row in entries] == ["in"] * 3 + ["out"] * 3
    assert {row["line_no"] for row in entries} == {1}
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "0" and str(heads[0]["value"]) == "0.00"
    card, posted = books.play(eng, owner, fields)
    assert posted["data"]["number"] == "GR-2026-00002"
    assert books.rows(card)["Serials"]["value"] == "P-101 to P-103"
