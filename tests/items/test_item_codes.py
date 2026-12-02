"""Item codes: explicit codes, the next-code counter and finding by code."""
import sys

import pytest
from sqlalchemy import select

sys.path.insert(0, "tests")
from bookdiff import changes, snapshot

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core import masters
from erpclaw_core.plugins import REGISTRY


def propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest)


def test_second_item_with_same_code_is_refused(engine):
    first = propose(engine, "add_item", {"name": "Bolt M8x30", "price": "0.25",
                                        "code": "BLT-M8-030", "kind": "stock",
                                        "valuation_method": "fifo"})
    assert first.status == "card"
    assert approve(engine, first).status == "committed"
    with pytest.raises(Refusal) as exc:
        propose(engine, "add_item", {"name": "Bolt M8x31", "price": "0.30",
                                    "code": "blt-m8-030"})
    assert exc.value.code == "code_exists"
    assert exc.value.message == "blt-m8-030 is already an item code."


def test_list_finds_an_item_by_its_code(engine):
    card = propose(engine, "add_item", {"name": "Bolt M8x30", "price": "0.25",
                                       "code": "BLT-M8-030"})
    assert approve(engine, card).status == "committed"
    contract = REGISTRY.contracts["list_items"]
    with engine.connect() as conn:
        from erpclaw_core.db import read_only

        with read_only(engine) as ro:
            ctx = company_ctx(ro)
            found = contract.run(ctx, contract.input_model(query="blt-m8"))
            assert "BLT-M8-030" in found.text
            assert "Bolt M8x30" in found.text
            missing = contract.run(ctx, contract.input_model(query="zzz-no-such"))
            assert "No items match" in missing.text


def test_auto_gives_first_and_second_codes(engine):
    one = propose(engine, "add_item", {"name": "Widget One", "price": "1.00", "code": "AUTO"})
    assert one.status == "card"
    assert ["Code", "ITEM-0001 (the next item code)"] in one.card["lines"]
    assert approve(engine, one).status == "committed"
    two = propose(engine, "add_item", {"name": "Widget Two", "price": "2.00", "code": "AUTO"})
    assert ["Code", "ITEM-0002 (the next item code)"] in two.card["lines"]
    assert approve(engine, two).status == "committed"
    with engine.connect() as conn:
        codes = {r["name"]: r["code"] for r in
                 conn.execute(select(m.item).where(m.item.c.name.in_(["Widget One", "Widget Two"]))).mappings()}
    assert codes == {"Widget One": "ITEM-0001", "Widget Two": "ITEM-0002"}


def test_counter_skips_a_hand_typed_code(engine):
    typed = propose(engine, "add_item", {"name": "Typed", "price": "1.00", "code": "ITEM-0003"})
    assert approve(engine, typed).status == "committed"
    one = propose(engine, "add_item", {"name": "First", "price": "1.00", "code": "AUTO"})
    assert ["Code", "ITEM-0001 (the next item code)"] in one.card["lines"]
    assert approve(engine, one).status == "committed"
    two = propose(engine, "add_item", {"name": "Second", "price": "1.00", "code": "AUTO"})
    assert ["Code", "ITEM-0002 (the next item code)"] in two.card["lines"]
    assert approve(engine, two).status == "committed"
    three = propose(engine, "add_item", {"name": "Third", "price": "1.00", "code": "AUTO"})
    assert ["Code", "ITEM-0004 (the next item code)"] in three.card["lines"]
    assert approve(engine, three).status == "committed"


def test_two_cards_with_same_peek_second_is_made_again(engine):
    first = propose(engine, "add_item", {"name": "Alpha", "price": "1.00", "code": "AUTO"})
    second = propose(engine, "add_item", {"name": "Beta", "price": "1.00", "code": "AUTO"})
    assert ["Code", "ITEM-0001 (the next item code)"] in first.card["lines"]
    assert ["Code", "ITEM-0001 (the next item code)"] in second.card["lines"]
    assert approve(engine, first).status == "committed"
    out = approve(engine, second)
    assert out.status == "superseded"
    assert out.card is not None
    assert ["Code", "ITEM-0002 (the next item code)"] in out.card["lines"]


def test_peek_writes_nothing_but_its_card(engine):
    before = snapshot(engine)
    card = propose(engine, "add_item", {"name": "Peeked", "price": "1.00", "code": "AUTO"})
    assert card.status == "card"
    assert set(changes(before, snapshot(engine))) == {"approval"}
    assert approve(engine, card).status == "committed"


def test_add_with_code_through_the_door(engine):
    person = door.person(engine)
    answered = door.act(engine, "add_item", {"name": "Door Bolt", "price": "0.40",
                                             "code": "BLT-D-1"}, person)
    assert answered["kind"] == "card"
    rows = [(r["label"], r["value"]) for r in answered["rows"]]
    assert ("Code", "BLT-D-1") in rows
    done = door.approve(engine, answered["card_id"], answered["digest"], person)
    assert done["kind"] == "posted"
