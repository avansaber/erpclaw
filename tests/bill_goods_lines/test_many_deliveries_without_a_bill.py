"""A supplier with many deliveries not yet billed: a new bill from them still gets its card, which names five of the
deliveries and says how many more there are."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.db import EVAL_MARK, mark_demo
from erpclaw_core.plugins import load_plugins
from erpclaw_core.setup import create_own_books

from conftest import empty_books

RENT = {"supplier": "Eurosup", "lines": [{"account": "Rent", "amount": "12.00"}]}


def _post(engine, owner, monkeypatch, action, fields, today="2026-11-09"):
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _books(monkeypatch, deliveries, supplier="Eurosup", quantity="2", rate=None):
    load_plugins()
    engine = empty_books()
    create_own_books(engine)
    mark_demo(engine, EVAL_MARK)
    owner = door.person(engine)
    _post(engine, owner, monkeypatch, "set_up_company",
          {"name": "Test Trading", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
           "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
    _post(engine, owner, monkeypatch, "add_supplier", {"name": supplier})
    _post(engine, owner, monkeypatch, "add_item", {"name": "Bolt", "price": "3.00", "unit": "each",
                                                    "kind": "stock", "valuation_method": "fifo"})
    numbers = [_post(engine, owner, monkeypatch, "record_goods_received",
                     {"supplier": supplier, "lines": [{"item": "Bolt", "quantity": quantity,
                                                       "rate": rate or str(3 + n)}],
                      "settlement": "still_owed"})["data"].get("number") for n in range(deliveries)]
    return engine, owner, numbers


def _said(card):
    """The warnings about the deliveries, each inside the bound of a warning."""
    said = [w for w in card["warnings"] if "still owed" in w or w.startswith("Still owed on") or w.startswith("Name one in goods_received")]
    assert all(len(w) <= 300 for w in said), said
    return said


def _list(card):
    (listed,) = [w for w in card["warnings"] if w.startswith("Still owed on ")]
    return listed


def test_twelve_deliveries_without_a_bill_name_five_and_the_rest_are_counted(monkeypatch):
    engine, owner, _ = _books(monkeypatch, 12)
    card = door.act(engine, "record_bill", dict(RENT), owner)
    assert card["kind"] == "card", card
    said = _list(card)
    assert said.count("GR-") == 5
    assert said.endswith(" and 7 more.")
    assert len(_said(card)) == 3


def test_five_or_fewer_deliveries_are_all_named_without_a_count(monkeypatch):
    engine, owner, _ = _books(monkeypatch, 5)
    card = door.act(engine, "record_bill", dict(RENT), owner)
    assert card["kind"] == "card", card
    said = _list(card)
    assert said.count("GR-") == 5 and " more" not in said


def test_undo_one_delivery_then_ask_for_the_same_bill_again(monkeypatch):
    engine, owner, numbers = _books(monkeypatch, 7)
    first = door.act(engine, "record_bill", dict(RENT), owner)
    assert first["kind"] == "card", first
    assert _list(first).endswith(" and 2 more.")
    _post(engine, owner, monkeypatch, "reverse_goods_received", {"delivery": numbers[-1]})
    again = door.act(engine, "record_bill", dict(RENT), owner)
    assert again["kind"] == "card", again
    assert _list(again).endswith(" and 1 more.")
    done = door.approve(engine, again["card_id"], again["digest"], owner)
    assert done["kind"] == "posted", done


def test_a_long_supplier_name_and_large_amounts_still_get_a_card(monkeypatch):
    engine, owner, _ = _books(monkeypatch, 7, supplier="Northwind Industrial Supplies", quantity="1000",
                              rate="12.50")
    card = door.act(engine, "record_bill", {**RENT, "supplier": "Northwind Industrial Supplies"}, owner)
    assert card["kind"] == "card", card
    assert _list(card).count("GR-") == 5 and "(12,500.00 USD)" in _list(card)
    assert _list(card).endswith(" and 2 more.")
    _said(card)


def test_a_supplier_name_as_long_as_the_card_takes_and_the_largest_amounts_still_get_a_card(monkeypatch):
    # the longest name the bill card itself takes: its line "Owed to <name> after this bill" is at most 120 characters
    name = ("Northwind " + "Industrial " * 17 + "Supplies")[:96]
    engine, owner, _ = _books(monkeypatch, 7, supplier=name, quantity="1", rate="99999999999999")
    card = door.act(engine, "record_bill", {**RENT, "supplier": name}, owner)
    assert card["kind"] == "card", card
    assert "(99,999,999,999,999.00 USD)" in _list(card)
    _said(card)
