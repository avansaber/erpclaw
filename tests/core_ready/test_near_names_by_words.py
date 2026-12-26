"""A new name comes near a name of the books only by its words: every word of the shorter name in the longer one,
or as many words and each near its partner, or one letter apart without the spaces."""
from __future__ import annotations

from erpclaw_core import door, masters
from erpclaw_core.common import company_ctx


def _items(engine, *names):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for name in names:
            masters.create_item(ctx, name, "10.00")


def _warnings(engine, action, fields):
    card = door.act(engine, action, fields, door.person(engine))
    assert card["kind"] == "card", card
    return card["warnings"]


def test_a_name_with_other_words_is_not_near(engine):
    _items(engine, "Cabin kit", "Yellow Brick pallet")
    assert not any("is already a" in w for w in _warnings(engine, "add_item", {"name": "Cabinet", "price": "5.00"}))
    assert not any("is already a" in w for w in _warnings(
        engine, "add_item", {"name": "Red Brick pallet", "price": "5.00"}))
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Cabin kit")
    assert not any("is already a" in w for w in _warnings(engine, "add_supplier", {"name": "Cabinet"}))


def test_a_name_with_the_same_words_or_one_letter_apart_is_near(engine):
    _items(engine, "Water tank, 40 gal")
    assert "Water tank, 40 gal is already an item; this adds Water tank 40-gal as another one." in _warnings(
        engine, "add_item", {"name": "Water tank 40-gal", "price": "5.00"})
    assert "Water tank, 40 gal is already an item; this adds Water tank 40 gal fitted as another one." in _warnings(
        engine, "add_item", {"name": "Water tank 40 gal fitted", "price": "5.00"})
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "customer", "Lakeside Parts")
    assert "Lakeside Parts is already a customer; this adds Lakeside Part as another one." in _warnings(
        engine, "add_customer", {"name": "Lakeside Part"})
