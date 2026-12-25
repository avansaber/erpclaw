"""A warehouse typed as a part of its name is used, and the card says how it was read."""
from __future__ import annotations

from test_change import _approve, _propose, own, warehouses  # noqa: F401


def test_part_of_a_warehouse_name_has_the_note(own):
    card = _propose(own, "change_warehouse", {"warehouse": "Main", "name": "Main Store"})
    assert dict(card.card["lines"])["Warehouse"] == "Main Warehouse"
    assert [(p["field"], p["why"], p["text"]) for p in card.card.get("filled_in", []) if p["why"] == "read_as"] == [
        ("warehouse", "read_as", "You said Main. In the books: Main Warehouse.")]
    _approve(own, card)
