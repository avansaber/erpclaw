"""A unit word that no unit of the books holds asks, with the units of the item only.

The unit field of a tool call is matched against the units of the books, never read for its meaning. "pieces" or
"jars" that no unit holds stay a question. The question lists the units of this item alone (stock, buying,
selling), not the case sizes of other items, and names its stock unit, so that one answer is enough. A unit of
the books with the said name wins, with its own factor.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.masters import find_item
from erpclaw_core.units import Converted, stock_quantity


def _approve(engine, owner, action: str, fields: dict) -> None:
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _item_with_unit(engine, owner, item: str, stock: str, other: str, factor: str, use: str) -> None:
    _approve(engine, owner, "add_item", {"name": item, "price": "10.00", "unit": stock})
    _approve(engine, owner, "add_unit", {"name": other, "category": stock, "factor": factor})
    _approve(engine, owner, "set_item_units", {"item": item, use: other})


def _convert(engine, item: str, quantity: str, unit: str) -> Converted:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return stock_quantity(ctx, find_item(ctx, item), Decimal(quantity), unit)


def _asked(engine, item: str, quantity: str, unit: str) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _convert(engine, item, quantity, unit)
    return caught.value


def test_three_pieces_of_an_item_kept_by_weight_ask_with_its_own_units(engine):
    owner = door.person(engine)
    _item_with_unit(engine, owner, "Flour", "kg", "sack", "25", "purchase_unit")
    _item_with_unit(engine, owner, "Sugar", "kg", "bag", "50", "purchase_unit")

    asked = _asked(engine, "Flour", "3", "pieces")
    assert asked.code == "unit_unknown"
    assert str(asked) == "I can't find a unit called 'pieces'. The units of Flour are kg (its stock unit) and sack (25 kg)."
    assert asked.options == ["kg", "sack"]  # the bag of Sugar is not a unit of Flour
    assert [c["label"] for c in asked.data["choices"]] == ["kg", "sack"]
    assert asked.data["field"] == "unit"


def test_five_jars_ask_once_with_the_units_of_the_item_only(engine):
    owner = door.person(engine)
    _item_with_unit(engine, owner, "Pear Chutney", "each", "case", "12", "sales_unit")
    _approve(engine, owner, "add_item", {"name": "Olives", "price": "4.00", "unit": "each"})
    _approve(engine, owner, "add_unit", {"name": "tray", "category": "each", "factor": "24"})
    _approve(engine, owner, "set_item_units", {"item": "Olives", "sales_unit": "tray"})

    asked = _asked(engine, "Pear Chutney", "5", "jars")
    assert asked.code == "unit_unknown"
    assert str(asked) == ("I can't find a unit called 'jars'. The units of Pear Chutney are each (its stock unit) "
                          "and case (12 each).")
    assert asked.options == ["each", "case"]  # not the tray of Olives
    # one answer is enough: the stock unit the question names gives the quantity, and no second question comes
    assert _convert(engine, "Pear Chutney", "5", asked.options[0]) == Converted(Decimal("5.0000"), "each",
                                                                              Decimal("1.000000"))


def test_a_unit_of_another_category_asks_with_the_units_of_the_item_only(engine):
    owner = door.person(engine)
    _item_with_unit(engine, owner, "Pear Chutney", "each", "case", "12", "sales_unit")
    _approve(engine, owner, "add_item", {"name": "Olives", "price": "4.00", "unit": "each"})
    _approve(engine, owner, "add_unit", {"name": "tray", "category": "each", "factor": "24"})
    _approve(engine, owner, "add_unit", {"name": "kg", "category": "weight", "factor": "1"})

    asked = _asked(engine, "Pear Chutney", "2", "kg")
    assert asked.code == "unit_wrong_category"
    assert str(asked) == "Kg is a weight unit. Each is the stock unit: both must share a category."
    assert asked.options == ["each", "case"]


def test_a_unit_of_the_books_named_piece_wins(engine):
    owner = door.person(engine)
    _item_with_unit(engine, owner, "Wool Socks", "pair", "piece", "0.5", "sales_unit")
    # the unit of the books, with its own factor: three pieces are one and a half pairs, never three of the stock unit
    assert _convert(engine, "Wool Socks", "3", "pieces") == Converted(Decimal("1.5000"), "pair", Decimal("0.500000"))
