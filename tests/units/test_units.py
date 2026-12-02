"""The two unit cards through the door on made-up books.

Adding a unit and setting an item's buying and selling units post nothing:
across every test only `approval`, `operation_outcome`, `uom`, `item` (the
three unit columns) and `audit_log` change for the cards themselves.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

ALLOWED = {"approval", "operation_outcome", "uom", "item", "audit_log"}
NOTHING_POSTED = {"text": "Nothing is posted.", "amount": None}


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Unit Card Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for name, rate in (("Nails", "0.10"), ("Copper Wire", "28.00")):
            made = door.act(eng, "add_item", {"name": name, "price": rate, "unit": "each"}, owner)
            assert made["kind"] == "card", made
            assert door.approve(eng, made["card_id"], made["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _uom_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.uom)).mappings()]


def _item_row(eng, name):
    with eng.connect() as conn:
        return dict(conn.execute(select(m.item).where(m.item.c.name == name)).mappings().one())


def _labels(card):
    return [(row["label"], row["value"]) for row in card["rows"]]


def test_add_unit_card_approve_writes_both_rows(books):
    eng, owner = books
    before = snapshot(eng)
    card = door.act(eng, "add_unit", {"name": "box", "category": "each", "factor": "1000"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Add a unit"
    assert _labels(card) == [("Company", "Unit Card Co"), ("Unit", "box"), ("Category", "each"),
                            ("Conversion", "1 box = 1000 each"), ("Rounding", "2 places")]
    assert card["books"] == [NOTHING_POSTED]
    assert card["filled_in"] == [{"field": "rounding", "value": "2", "why": "standard",
                                 "text": "2: you did not send rounding, and the standard value is 2."}]
    assert "business_date" not in card
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added the unit box: 1 box = 1000 each."
    assert posted["data"] == {"name": "box", "category": "each", "factor": "1000", "rounding": 2}
    assert posted["amounts"] == [] and posted["ledger"] == []
    rows = {r["name"]: r for r in _uom_rows(eng)}
    assert set(rows) == {"each", "box"}
    assert (rows["each"]["category"], rows["each"]["factor"], rows["each"]["rounding"]) == ("each", "1", 2)
    assert (rows["box"]["category"], rows["box"]["factor"], rows["box"]["rounding"]) == ("each", "1000", 2)
    diff = changes(before, snapshot(eng))
    assert set(diff) <= ALLOWED, diff


def test_add_unit_new_category_base_and_sent_rounding(books):
    eng, owner = books
    card = door.act(eng, "add_unit", {"name": "pallet", "category": "count", "factor": "1",
                                     "rounding": 0}, owner)
    assert card["kind"] == "card", card
    assert _labels(card) == [("Company", "Unit Card Co"), ("Unit", "pallet"),
                            ("Category", "count (new)"), ("Conversion", "1 pallet = 1 pallet"),
                            ("Rounding", "0 places")]
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added the unit pallet: 1 pallet = 1 pallet."
    rows = {r["name"]: r for r in _uom_rows(eng)}
    assert rows["pallet"]["category"] == "count" and rows["pallet"]["rounding"] == 0


@pytest.mark.parametrize("factor", ["0", "0.000000", "-2", "-0.5", "1.0000001", "0.0000001", "ten",
                                    "1/2", "NaN", "Infinity", "1e40"])
def test_add_unit_bad_factor_texts(books, factor):
    eng, owner = books
    before = snapshot(eng)
    out = door.act(eng, "add_unit", {"name": "crate", "category": "each", "factor": factor}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_factor"
    assert out["text"] == "A factor is above zero, with at most 6 decimals."
    assert out["field"] == "factor"
    assert changes(before, snapshot(eng)) == {}


def test_add_unit_new_category_needs_factor_one_with_category_choices(books):
    eng, owner = books
    out = door.act(eng, "add_unit", {"name": "box", "category": "count", "factor": "1000"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_factor"
    assert out["text"] == "Count is a new category, so its first unit is its base, with factor 1."
    assert out["field"] == "category"
    assert [c["label"] for c in out["choices"]] == ["each"]
    assert out["choices"] == [{"label": "each", "fields": {"category": "each"}}]


def test_add_unit_second_base_is_refused(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    out = door.act(eng, "add_unit", {"name": "dozen", "category": "each", "factor": "1"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_factor"
    assert out["text"] == "Each is already the base unit of each."


def test_add_unit_repeat_and_lock(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    same = door.act(eng, "add_unit", {"name": "box", "category": "each", "factor": "1000"}, owner)
    assert same["kind"] == "refusal", same
    assert same["code"] == "unit_exists"
    assert same["text"] == "Box is already a unit: 1 box = 1000 each."
    plural = door.act(eng, "add_unit", {"name": "Boxes", "category": "Each", "factor": "1000.0"}, owner)
    assert plural["kind"] == "refusal", plural
    assert (plural["code"], plural["text"]) == ("unit_exists", same["text"])
    other_factor = door.act(eng, "add_unit", {"name": "box", "category": "each", "factor": "12"}, owner)
    assert other_factor["kind"] == "refusal", other_factor
    assert other_factor["code"] == "category_locked"
    assert other_factor["text"] == ("Box is already a unit: 1 box = 1000 each. "
                                    "A unit never changes; add one with a new name.")
    other_category = door.act(eng, "add_unit", {"name": "box", "category": "count", "factor": "1"}, owner)
    assert other_category["kind"] == "refusal", other_category
    assert (other_category["code"], other_category["text"]) == ("category_locked", other_factor["text"])


def test_add_unit_near_name_still_creates(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    card, posted = _approve(eng, owner, "add_unit", {"name": "bx", "category": "each", "factor": "2"})
    assert ("Conversion", "1 bx = 2 each") in _labels(card)
    assert posted["text"] == "Added the unit bx: 1 bx = 2 each."
    _approve(eng, owner, "add_unit", {"name": "Meter", "category": "length", "factor": "1"})
    _approve(eng, owner, "add_unit", {"name": "Kilometer", "category": "length", "factor": "1000"})
    rod, _ = _approve(eng, owner, "add_unit", {"name": "Millimeter", "category": "length",
                                              "factor": "0.001"})
    assert ("Conversion", "1 Millimeter = 0.001 Meter") in _labels(rod)


def test_add_unit_with_a_decimal_factor_commits_its_exact_text(books):
    """A unit smaller than its category's base has a factor below one, stored as its exact text."""
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "kg", "category": "weight", "factor": "1"})
    card, posted = _approve(eng, owner, "add_unit", {"name": "gram", "category": "weight", "factor": "0.001"})
    assert ("Conversion", "1 gram = 0.001 kg") in _labels(card)
    assert posted["text"] == "Added the unit gram: 1 gram = 0.001 kg."
    _approve(eng, owner, "add_unit", {"name": "pound", "category": "weight", "factor": "0.453592"})
    assert sorted((r["name"], r["factor"]) for r in _uom_rows(eng) if r["category"] == "weight") == [
        ("gram", "0.001"), ("kg", "1"), ("pound", "0.453592")]


def test_add_unit_stores_its_factor_as_canonical_text(books):
    """A factor sent with trailing zeros or an exponent is stored and shown in plain notation."""
    eng, owner = books
    card, posted = _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000.000"})
    assert ("Conversion", "1 box = 1000 each") in _labels(card)
    assert posted["text"] == "Added the unit box: 1 box = 1000 each."
    _approve(eng, owner, "add_unit", {"name": "crate", "category": "each", "factor": "1E+4"})
    assert sorted((r["name"], r["factor"]) for r in _uom_rows(eng) if r["name"] in ("box", "crate")) == [
        ("box", "1000"), ("crate", "10000")]


def test_set_item_units_card_approve_and_backfill(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    before = snapshot(eng)
    card = door.act(eng, "set_item_units", {"item": "Nails", "purchase_unit": "box"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Set the units of an item"
    assert _labels(card) == [("Company", "Unit Card Co"), ("Item", "Nails"),
                            ("Buying unit", "each → box (1 box = 1000 each)")]
    assert card["books"] == [NOTHING_POSTED]
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Set the units of Nails."
    assert posted["data"] == {"item": "Nails", "unit": "each", "purchase_unit": "box",
                             "sales_unit": None}
    assert posted["amounts"] == [] and posted["ledger"] == []
    row = _item_row(eng, "Nails")
    assert (row["unit"], row["purchase_unit"], row["sales_unit"]) == ("each", "box", None)
    assert {r["name"] for r in _uom_rows(eng)} == {"each", "box"}
    diff = changes(before, snapshot(eng))
    assert set(diff) <= ALLOWED, diff


def test_set_item_units_stock_name_stores_null_and_keeps_rest(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    _approve(eng, owner, "set_item_units", {"item": "Nails", "purchase_unit": "box"})
    card, posted = _approve(eng, owner, "set_item_units",
                            {"item": "Nails", "purchase_unit": "each", "sales_unit": "box"})
    assert _labels(card) == [("Company", "Unit Card Co"), ("Item", "Nails"),
                            ("Buying unit", "box → each (1 each = 1 each)"),
                            ("Selling unit", "each → box (1 box = 1000 each)")]
    assert posted["data"]["purchase_unit"] is None
    row = _item_row(eng, "Nails")
    assert (row["unit"], row["purchase_unit"], row["sales_unit"]) == ("each", None, "box")


def test_set_item_units_unknown_with_category_choices(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    out = door.act(eng, "set_item_units", {"item": "Nails", "sales_unit": "crate"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_unknown"
    assert out["text"] == "I can't find a unit called 'crate'."
    assert [c["label"] for c in out["choices"]] == ["box", "each"]
    assert out["choices"][0] == {"label": "box", "fields": {"sales_unit": "box"}}
    assert out["field"] == "sales_unit"


def test_set_item_units_wrong_category_names_both(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    _approve(eng, owner, "add_unit", {"name": "kg", "category": "weight", "factor": "1"})
    out = door.act(eng, "set_item_units", {"item": "Nails", "purchase_unit": "kg"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_wrong_category"
    assert out["text"] == "Kg is a weight unit. Each is the stock unit: both must share a category."
    assert [c["label"] for c in out["choices"]] == ["box", "each"]
    assert out["field"] == "purchase_unit"


def _mark_stock(eng, name):
    from erpclaw_core import masters
    from erpclaw_core.common import company_ctx

    with eng.begin() as conn:
        item_id = conn.execute(select(m.item.c.id).where(m.item.c.name == name)).scalar_one()
        masters.mark_stock_item(company_ctx(conn), item_id)


def test_set_item_units_stock_change_service_ok_stock_refused(books):
    eng, owner = books
    _approve(eng, owner, "add_unit", {"name": "spool", "category": "each", "factor": "50"})
    card, posted = _approve(eng, owner, "set_item_units", {"item": "Nails", "unit": "spool"})
    assert _labels(card) == [("Company", "Unit Card Co"), ("Item", "Nails"),
                            ("Stock unit", "each → spool (1 spool = 50 each)")]
    assert posted["data"] == {"item": "Nails", "unit": "spool", "purchase_unit": None,
                             "sales_unit": None}
    assert _item_row(eng, "Nails")["unit"] == "spool"
    _mark_stock(eng, "Copper Wire")
    out = door.act(eng, "set_item_units", {"item": "Copper Wire", "unit": "spool"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_change_after_stock"
    assert out["text"] == ("Copper Wire is kept in stock, so its stock unit stays each. "
                           "Its buying and selling units can change.")
    assert out["field"] == "unit"
    kept, _ = _approve(eng, owner, "set_item_units",
                       {"item": "Copper Wire", "purchase_unit": "spool"})
    assert ("Buying unit", "each → spool (1 spool = 50 each)") in _labels(kept)


def test_set_item_units_nothing_to_change_and_item_lookup(books):
    eng, owner = books
    same = door.act(eng, "set_item_units", {"item": "Nails"}, owner)
    assert same["kind"] == "refusal", same
    assert (same["code"], same["text"]) == ("change_missing", "What would you like to change?")
    unknown = door.act(eng, "set_item_units", {"item": "Screws", "purchase_unit": "each"}, owner)
    assert unknown["kind"] == "refusal", unknown
    assert unknown["code"] == "item_unknown"
    made = door.act(eng, "add_item", {"name": "Copper Rod", "price": "30.00", "unit": "each"}, owner)
    assert made["kind"] == "card", made
    assert door.approve(eng, made["card_id"], made["digest"], owner)["kind"] == "posted"
    ambiguous = door.act(eng, "set_item_units", {"item": "Copper", "purchase_unit": "each"}, owner)
    assert ambiguous["kind"] == "refusal", ambiguous
    assert ambiguous["code"] == "item_ambiguous"
    assert [c["label"] for c in ambiguous["choices"]] == ["Copper Rod", "Copper Wire"]


def test_virtual_base_row_is_written_once_for_two_cards(books):
    eng, owner = books
    first, _ = _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    assert ("Category", "each") in _labels(first)
    second, _ = _approve(eng, owner, "add_unit", {"name": "pallet", "category": "each",
                                                 "factor": "50000"})
    assert ("Conversion", "1 pallet = 50000 each") in _labels(second)
    rows = {r["name"]: r for r in _uom_rows(eng)}
    assert set(rows) == {"each", "box", "pallet"}
    assert rows["each"]["factor"] == "1"


def test_set_item_units_backfills_a_virtual_unit_once_for_two_cards(books):
    eng, owner = books
    for name, unit in (("Widget", "aa"), ("Gadget", "bb"), ("Doodad", "aa")):
        made = door.act(eng, "add_item", {"name": name, "price": "5.00", "unit": unit}, owner)
        assert made["kind"] == "card", made
        assert door.approve(eng, made["card_id"], made["digest"], owner)["kind"] == "posted"
    assert _uom_rows(eng) == []
    first, _ = _approve(eng, owner, "set_item_units", {"item": "Widget", "unit": "bb"})
    assert ("Stock unit", "aa → bb (1 bb = 1 bb)") in _labels(first)
    second, _ = _approve(eng, owner, "set_item_units", {"item": "Gadget", "unit": "aa"})
    assert ("Stock unit", "bb → aa (1 aa = 1 aa)") in _labels(second)
    rows = {r["name"]: r for r in _uom_rows(eng)}
    assert set(rows) == {"aa", "bb"}
    assert (rows["aa"]["category"], rows["aa"]["factor"]) == ("aa", "1")
    assert (rows["bb"]["category"], rows["bb"]["factor"]) == ("bb", "1")


def test_superseded_card_remade_when_unit_arrives_between(books):
    eng, owner = books
    first = door.act(eng, "add_unit", {"name": "box", "category": "each", "factor": "1000"}, owner)
    assert first["kind"] == "card", first
    _approve(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    out = door.approve(eng, first["card_id"], first["digest"], owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_exists"
    assert out["text"].startswith("Something changed since that card was made, so nothing was saved: ")


def _latest_approval(eng):
    with eng.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).order_by(
            m.approval.c.created_at.desc(), m.approval.c.id.desc())).first()
    return row[0], row[1]


def test_books_server_tool_call_waits_for_both_cards(books):
    import asyncio
    import json

    from mcp import Client

    from erpclaw_books_server.app import build_app
    from erpclaw_books_server.settings import Settings

    eng, owner = books

    async def scenario():
        settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                            public_url="http://127.0.0.1:8001", tools=None,
                            link_request="auto", open_page=True, open_token="5" * 43)
        built = build_app(eng, settings=settings, person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "add_unit", {"name": "box", "category": "each", "factor": "1000"},
                meta={"ai.opencode/sessionID": "units-1"})
            assert result.is_error is False
            out = json.loads(result.content[0].text)
            assert out["kind"] == "card_waits" and "link" in out
            assert out["action"] == "add_unit"
            card_id, digest = _latest_approval(eng)
            assert door.approve(eng, card_id, digest, owner)["kind"] == "posted"
            result = await client.call_tool(
                "set_item_units", {"item": "Nails", "purchase_unit": "box"},
                meta={"ai.opencode/sessionID": "units-2"})
            assert result.is_error is False
            out = json.loads(result.content[0].text)
            assert out["kind"] == "card_waits" and "link" in out
            assert out["action"] == "set_item_units"
            card_id, digest = _latest_approval(eng)
            posted = door.approve(eng, card_id, digest, owner)
            assert posted["kind"] == "posted", posted
            assert posted["text"] == "Set the units of Nails."

    asyncio.run(scenario())
    assert _item_row(eng, "Nails")["purchase_unit"] == "box"


def test_offered_schemas_hold_text_factor_and_integer_rounding():
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    add = REGISTRY.contracts["add_unit"].tool_schema()["function"]
    assert add["description"] == "Add a unit of measure with its factor to the base unit of its category."
    props = add["parameters"]["properties"]
    assert set(props) == {"name", "category", "factor", "rounding"}
    assert props["name"]["type"] == "string"
    assert props["name"]["description"] == "Unit name, e.g. box."
    assert (props["name"]["minLength"], props["name"]["maxLength"]) == (1, 20)
    assert props["factor"]["type"] == "string"
    assert "each" not in props["factor"]["description"]
    rounding_types = {props["rounding"].get("type")} | {
        branch.get("type") for branch in props["rounding"].get("anyOf", [])}
    assert rounding_types >= {"integer"} and "number" not in rounding_types
    assert add["parameters"]["required"] == ["name", "category", "factor"]
    assert REGISTRY.contracts["add_unit"].no_date_reason == {"en": "adding a unit posts nothing."}
    move = REGISTRY.contracts["set_item_units"].tool_schema()["function"]
    assert move["description"] == "Set the stock, buying and selling units of an item."
    units = move["parameters"]["properties"]
    assert set(units) == {"item", "purchase_unit", "sales_unit", "unit"}
    assert units["purchase_unit"]["description"] == "Buying unit. Leave out to keep it."
    assert units["sales_unit"]["description"] == "Selling unit. Leave out to keep it."
    assert units["unit"]["description"] == "Stock unit, only for an item not kept in stock."
    assert move["parameters"]["required"] == ["item"]
    assert REGISTRY.contracts["set_item_units"].no_date_reason == {
        "en": "setting the units of an item posts nothing."}
    for properties in (props, units):
        for spec in properties.values():
            assert "owner" not in spec.get("description", "").lower()
