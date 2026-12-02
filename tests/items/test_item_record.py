"""Lot and serial marks, shelf lives, minimal cards and the item list."""
import sys

import pytest
from sqlalchemy import select

sys.path.insert(0, "tests")

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.plugins import REGISTRY


def propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest)


def _filled(card):
    return {e["field"]: e for e in card.card.get("filled_in", [])}


def test_tracking_and_shelf_on_service_are_refused(engine):
    base = {"name": "Service Call", "price": "50.00", "kind": "service"}
    for fields in ({"lot_tracked": True}, {"lot_tracked": True, "lot_required_on": "receipt"},
                   {"serial_tracked": True}, {"shelf_life_days": 30},
                   {"min_shelf_life_days": 5}):
        with pytest.raises(Refusal) as exc:
            propose(engine, "add_item", dict(base, **fields))
        assert exc.value.code == "stock_fields_for_service"
    with pytest.raises(Refusal) as exc:
        propose(engine, "change_item", {"item": "Copper Wire", "lot_tracked": True})
    assert exc.value.code == "stock_fields_for_service"


def test_serial_set_and_cleared_on_stock_item(engine):
    card = propose(engine, "add_item", {"name": "Pump", "price": "100.00", "kind": "stock",
                                       "valuation_method": "fifo"})
    assert approve(engine, card).status == "committed"
    one = propose(engine, "change_item", {"item": "Pump", "serial_tracked": True})
    assert ["Serial numbers", "not tracked → tracked"] in one.card["lines"]
    assert approve(engine, one).status == "committed"
    with engine.connect() as conn:
        row = conn.execute(select(m.item).where(m.item.c.name == "Pump")).mappings().one()
        assert row["serial_tracked"] is True
    two = propose(engine, "change_item", {"item": "Pump", "serial_tracked": False})
    assert ["Serial numbers", "tracked → not tracked"] in two.card["lines"]
    assert approve(engine, two).status == "committed"


def test_minimal_add_card_is_as_before(engine):
    card = propose(engine, "add_item", {"name": "Widgets", "price": "25.00"})
    assert card.status == "card"
    assert set(_filled(card)) == {"unit", "kind"}
    labels = [line[0] for line in card.card["lines"]]
    assert labels == ["Company", "Item", "Kind", "Unit", "Selling price"]
    assert approve(engine, card).status == "committed"


def test_rename_card_is_as_before(engine):
    card = propose(engine, "change_item", {"item": "Copper Wire", "name": "Lakeside Parts"})
    assert card.card["lines"][1:3] == [["Item", "Copper Wire"], ["Name", "Copper Wire → Lakeside Parts"]]
    assert approve(engine, card).status == "committed"
    with engine.connect() as conn:
        row = conn.execute(select(m.item).where(m.item.c.name == "Lakeside Parts")).mappings().one()
        assert row["code"] is None


def test_add_card_shows_new_lines(engine):
    card = propose(engine, "add_item", {"name": "Bolt M8x30", "price": "0.25", "kind": "stock",
                                       "valuation_method": "fifo", "code": "BLT-M8-030",
                                       "status": "blocked_sale", "lot_tracked": True,
                                       "lot_required_on": "receipt", "shelf_life_days": 365,
                                       "min_shelf_life_days": 10})
    assert card.status == "card"
    assert ["Code", "BLT-M8-030"] in card.card["lines"]
    assert ["Status", "blocked for sale"] in card.card["lines"]
    assert ["Lots", "tracked, required on receipt"] in card.card["lines"]
    assert ["Shelf life", "365 days"] in card.card["lines"]
    assert ["Minimum shelf life at receipt", "10 days"] in card.card["lines"]
    assert set(_filled(card)) == {"unit", "warehouse"}
    assert approve(engine, card).status == "committed"


def test_change_card_shows_old_to_new(engine):
    one = propose(engine, "add_item", {"name": "P-200 Pump", "price": "20.00", "code": "P-200",
                                      "kind": "stock", "valuation_method": "fifo"})
    assert approve(engine, one).status == "committed"
    two = propose(engine, "add_item", {"name": "P-100 Pump", "price": "10.00", "code": "P-100",
                                      "kind": "stock", "valuation_method": "fifo"})
    assert approve(engine, two).status == "committed"
    card = propose(engine, "change_item", {"item": "P-100 Pump", "replaced_by": "P-200 Pump",
                                          "serial_tracked": True, "lot_tracked": True,
                                          "lot_required_on": "receipt"})
    assert card.status == "card"
    assert ["Status", "active → discontinued"] in card.card["lines"]
    assert ["Replaced by", "none → P-200 Pump"] in card.card["lines"]
    assert ["Lots", "not tracked → tracked, required on receipt"] in card.card["lines"]
    assert ["Serial numbers", "not tracked → tracked"] in card.card["lines"]
    assert approve(engine, card).status == "committed"


def test_list_shows_code_and_status_words(engine):
    one = propose(engine, "add_item", {"name": "Bolt M8x30", "price": "0.25", "code": "BLT-M8-030"})
    assert approve(engine, one).status == "committed"
    two = propose(engine, "add_item", {"name": "Old Bolt", "price": "0.10", "code": "OLD-1",
                                      "status": "blocked_sale"})
    assert approve(engine, two).status == "committed"
    contract = REGISTRY.contracts["list_items"]
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        found = contract.run(ctx, contract.input_model(query="BLT"))
        assert "BLT-M8-030 Bolt M8x30: 0.25 USD per each" in found.text
        assert "(blocked for sale)" in contract.run(ctx, contract.input_model(query="OLD")).text


def test_query_and_name_filter_together(engine):
    for name, code in (("Red Bolt", "R-1"), ("Red Nut", "R-2"), ("Blue Bolt", "B-1")):
        card = propose(engine, "add_item", {"name": name, "price": "1.00", "code": code})
        assert approve(engine, card).status == "committed"
    contract = REGISTRY.contracts["list_items"]
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        both = contract.run(ctx, contract.input_model(name_filter="bolt", query="R-"))
        assert "Red Bolt" in both.text
        assert "Red Nut" not in both.text
        assert "Blue Bolt" not in both.text


def test_list_through_the_door(engine):
    person = door.person(engine)
    answered = door.act(engine, "list_items", {"query": "copper"}, person)
    assert answered["kind"] == "read"
    assert "Copper Wire" in answered["text"]
