"""A change that sends a shorter items list names each line that leaves the order, and a kept line whose
quantity moves shows its old and new quantity."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.approvals import approve

from change_books import Books, ensure_registered


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    ensure_registered(monkeypatch)


def _books(engine) -> Books:
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    return b


def _labelled(card: dict, label: str) -> list[str]:
    return [value for name, value in card["lines"] if name == label]


def test_a_shorter_list_warns_for_the_leaving_line_and_shows_the_quantity_move(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": "2"}, {"item": "Copper Wire", "quantity": "2"}],
                  delivery_date="2026-11-22")
    assert so.status == "committed", so.text
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number, items=[{"item": "Circuit Board", "quantity": "1"}])
    assert card.status == "card", card.text
    shown = card.card
    assert shown["warnings"] == ["Copper Wire x 2 leaves the order."]
    assert _labelled(shown, "Item") == ["1 x Circuit Board @ 45.00 = 45.00"]
    assert _labelled(shown, "Quantity") == ["Circuit Board: 2 → 1"]
    assert _labelled(shown, "Total") == ["45.00 USD"]
    assert _labelled(shown, "Old total") == ["146.00 USD"]
    out = approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"number": number, "total": "45.00", "revision": 2}


def test_a_changed_order_changed_again_names_the_line_it_drops(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": "2"}], delivery_date="2026-11-22")
    number = so.data["number"]
    _, added = b.run("change_sales_order", order=number,
                     items=[{"item": "Circuit Board", "quantity": "2"}, {"item": "Copper Wire", "quantity": "1"}],
                     delivery_date="2026-11-25")
    assert added.status == "committed", added.text
    assert added.data == {"number": number, "total": "118.00", "revision": 2}
    card = b.propose("change_sales_order", order=number, items=[{"item": "Circuit Board", "quantity": "1"}])
    assert card.status == "card", card.text
    assert card.card["warnings"] == ["Copper Wire x 1 leaves the order."]
    assert _labelled(card.card, "Quantity") == ["Circuit Board: 2 → 1"]
    assert _labelled(card.card, "Total") == ["45.00 USD"]
    assert _labelled(card.card, "Old total") == ["118.00 USD"]
    assert _labelled(card.card, "Revision") == ["3"]


def test_the_leaving_line_shows_on_the_door_card(engine):
    """The card the chat shows comes through the door: the warning names the leaving line there too."""
    owner = door.person(engine)
    made = door.act(engine, "create_sales_order",
                    {"customer": "Hooli", "items": [{"item": "Circuit Board", "quantity": "1"},
                                                    {"item": "Copper Wire", "quantity": "3"}],
                     "delivery_date": "2026-12-22"}, owner)
    assert made["kind"] == "card", made
    posted = door.approve(engine, made["card_id"], made["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    card = door.act(engine, "change_sales_order",
                    {"order": number, "items": [{"item": "Circuit Board", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == ["Copper Wire x 3 leaves the order."]
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Total"] == "45.00 USD" and rows["Old total"] == "129.00 USD"
    assert "Quantity" not in rows


def test_a_kept_line_at_the_same_quantity_shows_no_move(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": "2"}], delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number,
                     items=[{"item": "Circuit Board", "quantity": "2"}, {"item": "Copper Wire", "quantity": "1"}])
    assert card.status == "card", card.text
    assert card.card["warnings"] == []
    assert _labelled(card.card, "Quantity") == []


def test_a_kept_line_whose_quantity_grows_shows_old_and_new(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": "2"}, {"item": "Copper Wire", "quantity": "1"}],
                  delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number,
                     items=[{"item": "Copper Wire", "quantity": "1.5"}, {"item": "Circuit Board", "quantity": "5"}])
    assert card.status == "card", card.text
    assert card.card["warnings"] == []
    assert _labelled(card.card, "Quantity") == ["Copper Wire: 1 → 1.5", "Circuit Board: 2 → 5"]
    assert _labelled(card.card, "Total") == ["267.00 USD"]


def test_a_date_only_change_shows_no_line_move(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": "2"}, {"item": "Copper Wire", "quantity": "1"}],
                  delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number, delivery_date="2026-11-29")
    assert card.status == "card", card.text
    assert card.card["warnings"] == []
    assert _labelled(card.card, "Quantity") == []
