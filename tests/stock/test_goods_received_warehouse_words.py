"""The words of the goods-received card for the warehouse it chose, through the door, on made-up books."""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_stock import service as stock
from test_goods_received_filled_in import ITEM, SUPPLIER, WAREHOUSE, filled_books  # noqa: F401

SECOND = "Second Warehouse"


def _add_item(eng, owner, name, warehouse=None):
    body = {"name": name, "price": "28.00", "unit": "each", "kind": "stock", "valuation_method": "fifo"}
    if warehouse:
        body["warehouse"] = warehouse
    card = door.act(eng, "add_item", body, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _receipt(eng, owner, *items, **extra):
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER, "date": "2026-11-15", "settlement": "still_owed", **extra,
        "lines": [{"item": name, "quantity": "2", "rate": "3.00"} for name in items]}, owner)
    assert card["kind"] == "card", card
    return card


def _warehouse_entry(card):
    found = [e for e in card.get("filled_in", []) if e["field"] == "warehouse"]
    return found[0] if found else None


def _plain_item(eng, name):
    """A stock item with no warehouse of its own, so the default of the books is the one left."""
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        item_id = new_id()
        conn.execute(m.item.insert().values(id=item_id, company_id=ctx.company_id, name=name, unit="each",
                                            standard_rate="1"))
        stock.make_stock_item(ctx, item_id, "fifo")


def _second_warehouse(eng):
    with eng.begin() as conn:
        stock.create_warehouse(company_ctx(conn), SECOND)


def test_one_warehouse_says_it_is_the_only_one(filled_books):
    eng, owner = filled_books
    entry = _warehouse_entry(_receipt(eng, owner, ITEM))
    assert entry["why"] == "only_one"
    assert entry["text"] == f"{WAREHOUSE}: you did not name a warehouse, and it is the only one."


def test_one_warehouse_says_only_one_even_with_the_items_own(filled_books):
    eng, owner = filled_books
    _add_item(eng, owner, "Brass Rod", WAREHOUSE)
    entry = _warehouse_entry(_receipt(eng, owner, "Brass Rod"))
    assert entry["why"] == "only_one"
    assert entry["text"].endswith("and it is the only one.")


def test_two_warehouses_say_the_default_of_the_books(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    _plain_item(eng, "Plain Bolt")
    entry = _warehouse_entry(_receipt(eng, owner, "Plain Bolt"))
    assert entry["why"] == "company_default"
    assert entry["value"] == WAREHOUSE
    assert entry["text"] == (f"{WAREHOUSE}: you did not name a warehouse, "
                             "so the default warehouse of the books is used.")


def test_two_warehouses_say_the_items_own_warehouse(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    _add_item(eng, owner, "Copper Wire", SECOND)
    entry = _warehouse_entry(_receipt(eng, owner, "Copper Wire"))
    assert entry["why"] == "item_default"
    assert entry["text"] == f"{SECOND}: you did not name a warehouse, so the item's own warehouse is used."


def test_lines_with_different_reasons_and_one_warehouse_say_each_items_default(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    _add_item(eng, owner, "Brass Rod", WAREHOUSE)
    _plain_item(eng, "Plain Bolt")
    entry = _warehouse_entry(_receipt(eng, owner, "Plain Bolt", "Brass Rod"))
    assert entry["why"] == "defaults"
    assert entry["text"] == (f"{WAREHOUSE}: you did not name a warehouse, "
                             "so the default warehouse of each item is used.")


def test_lines_with_the_same_reason_keep_that_reason(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    _add_item(eng, owner, "Brass Rod", WAREHOUSE)
    _add_item(eng, owner, "Tin Plate", WAREHOUSE)
    entry = _warehouse_entry(_receipt(eng, owner, "Brass Rod", "Tin Plate"))
    assert entry["why"] == "item_default"


def test_lines_for_different_warehouses_say_nothing_about_one(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    _add_item(eng, owner, "Copper Wire", SECOND)
    assert _warehouse_entry(_receipt(eng, owner, ITEM, "Copper Wire")) is None


def test_a_named_warehouse_says_nothing(filled_books):
    eng, owner = filled_books
    _second_warehouse(eng)
    assert _warehouse_entry(_receipt(eng, owner, ITEM, warehouse=SECOND)) is None
