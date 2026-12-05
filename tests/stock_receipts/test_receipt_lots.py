"""Receipts with lots and expiry: a named lot, a required lot, two lines sharing one
lot, an expired lot that posts with a warning, and lot numbers the code gives."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _ready(eng, owner):
    books.add_stock_item(eng, owner, "Glass Jar", price="5.00", method="fifo")
    books.add_stock_item(eng, owner, "Widget", price="12.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Glass Jar", lot_tracked=True, lot_required_on="receipt")


def _receipt(item, quantity, rate, **more):
    line = {"item": item, "quantity": quantity, "rate": rate}
    line.update(more)
    return {"supplier": books.SUPPLIER, "settlement": "still_owed",
            "warehouse": books.WAREHOUSE, "lines": [line]}


def test_model_sees_lot_and_expiry():
    seen = books.offered_line_schema()["properties"]
    assert "lot" in seen and "expiry" in seen


def test_lot_with_expiry(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt(
        "Glass Jar", "100", "5.00", lot="A-77", expiry="2027-06-30"))
    assert books.filled_map(card) == {"date": books.TODAY}
    found = books.rows(card)
    assert found["Glass Jar"]["amounts"] == ["5.00", "500.00"]
    assert found["Lot A-77"]["value"] == "100 each, a new lot, expiring 30 Jun 2027"
    assert found["Total"]["amounts"] == ["500.00"]
    assert found["Total owed"]["amounts"] == ["500.00"]
    assert posted["data"]["number"] == "GR-2026-00001"
    lots = books.lot_rows(eng)
    assert [(row["number"], row["expiry_date"].isoformat()) for row in lots] == [
        ("A-77", "2027-06-30")]
    entries = books.entry_rows(eng)
    assert len(entries) == 1 and entries[0]["lot_id"] == lots[0]["id"]
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "100" and str(heads[0]["value"]) == "500.00"


def test_missing_lot_refused_then_two_lots_received(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt("Glass Jar", "100", "5.00", lot="A-77"))
    assert books.rows(card)["Glass Jar"]["amounts"] == ["5.00", "500.00"]
    assert books.rows(card)["Lot A-77"]["value"] == "100 each, a new lot"
    assert posted["data"]["number"] == "GR-2026-00001"
    out = books.refuse(eng, owner, _receipt("Glass Jar", "10", "5.00"))
    assert out["code"] == "lot_required", out
    assert out["field"] == "lines.0.lot", out
    assert "Glass Jar" in out["text"], out
    out = books.refuse(eng, owner, _receipt("Widget", "1", "12.00", lot="W-1"))
    assert out["code"] == "lot_not_tracked", out
    assert "Widget" in out["text"] and "W-1" in out["text"], out
    card, posted = books.play(eng, owner, _receipt("Glass Jar", "10", "5.00", lot="A-78"))
    assert books.rows(card)["Glass Jar"]["amounts"] == ["5.00", "50.00"]
    assert books.rows(card)["Total owed"]["amounts"] == ["550.00"]
    assert posted["data"]["number"] == "GR-2026-00002"


def test_another_expiry_for_one_lot_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    books.play(eng, owner, _receipt("Glass Jar", "100", "5.00", lot="A-77", expiry="2027-06-30"))
    out = books.refuse(eng, owner, _receipt(
        "Glass Jar", "10", "5.00", lot="a-77", expiry="2028-01-01"))
    assert out["code"] == "lot_expiry_differs", out
    assert out["field"] == "lines.0.expiry", out


def test_two_lines_share_one_lot(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"item": "Glass Jar", "quantity": "60", "rate": "5.00", "lot": "B-7"},
                  {"item": "Glass Jar", "quantity": "40", "rate": "6.00", "lot": "B-7"}]})
    assert [row["label"] for row in card["rows"]].count("Lot B-7") == 2
    assert books.rows(card)["Total"]["amounts"] == ["540.00"]
    assert posted["data"]["number"] == "GR-2026-00001"
    lots = books.lot_rows(eng)
    assert [row["number"] for row in lots] == ["B-7"]
    entries = books.entry_rows(eng)
    assert [row["line_no"] for row in entries] == [1, 2]
    assert {row["lot_id"] for row in entries} == {lots[0]["id"]}
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "100" and str(heads[0]["value"]) == "540.00"


def test_expired_lot_posts_with_a_warning(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt(
        "Glass Jar", "50", "5.00", lot="OLD-1", expiry="2026-01-01"))
    assert "Lot OLD-1 expired on 1 Jan 2026." in card["warnings"], card["warnings"]
    assert books.rows(card)["Glass Jar"]["amounts"] == ["5.00", "250.00"]
    assert posted["data"]["number"] == "GR-2026-00001"


def test_short_shelf_life_warns(made):
    eng, owner = made
    _ready(eng, owner)
    books.mark_item(eng, "Glass Jar", min_shelf_life_days=30)
    card, posted = books.play(eng, owner, _receipt(
        "Glass Jar", "10", "5.00", lot="A-90", expiry="2026-11-20"))
    assert ("Lot A-90 of Glass Jar expires on 20 Nov 2026, 5 days after receipt, "
            "below the least 30 days." in card["warnings"]), card["warnings"]
    assert posted["data"]["number"] == "GR-2026-00001"


def test_lot_number_and_shelf_expiry_as_filled_pairs(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Flour", price="2.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Flour", lot_tracked=True, shelf_life_days=365)
    card, posted = books.play(eng, owner, _receipt("Flour", "100", "2.00"))
    assert books.filled_map(card) == {"date": books.TODAY, "lines.0.lot": "LOT-2026-00001",
                                      "lines.0.expiry": "2027-11-15"}, card.get("filled_in")
    assert books.rows(card)["Lot LOT-2026-00001"]["value"] == "100 each, a new lot, expiring 15 Nov 2027"
    assert posted["data"]["number"] == "GR-2026-00001"
    card, posted = books.play(eng, owner, _receipt("Flour", "50", "2.00"))
    assert books.filled_map(card)["lines.0.lot"] == "LOT-2026-00002"
    assert posted["data"]["number"] == "GR-2026-00002"


def test_card_made_again_when_another_took_the_number(made):
    from erpclaw_core import door

    eng, owner = made
    books.add_stock_item(eng, owner, "Flour", price="2.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Flour", lot_tracked=True)
    first = door.act(eng, "record_goods_received", _receipt("Flour", "100", "2.00"), owner)
    assert first["kind"] == "card", first
    assert books.filled_map(first)["lines.0.lot"] == "LOT-2026-00001"
    books.play(eng, owner, _receipt("Flour", "10", "2.00"))
    again = door.approve(eng, first["card_id"], first["digest"], owner)
    assert again["kind"] == "card", again
    assert again["card_id"] != first["card_id"]
    assert books.filled_map(again)["lines.0.lot"] == "LOT-2026-00002"
    posted = door.approve(eng, again["card_id"], again["digest"], owner)
    assert posted["kind"] == "posted", posted
    numbers = sorted(row["number"] for row in books.lot_rows(eng))
    assert numbers == ["LOT-2026-00001", "LOT-2026-00002"], numbers
