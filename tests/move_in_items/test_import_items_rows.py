"""Each row check of the items file: prices, kinds, names, codes and old ids.

One bad row refuses the whole card and stores nothing; a near name warns and
still imports. Unit and kind match without case and default quietly.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core import door
from erpclaw_core import models as m
from move_in_items_fixtures import (ITEMS_CSV, ITEMS_FILE, fresh_books, hold_csv, item_fields, play, refuse)


@pytest.fixture
def books(monkeypatch):
    with fresh_books(monkeypatch) as pair:
        yield pair


HEAD = "Item,Price,Unit,Kind,Valuation,Warehouse,Old ID\n"


def _held(eng, owner, content, name="rows.csv"):
    hold_csv(eng, owner["name"], name, content)
    return item_fields(name)


def _stored(eng):
    with eng.connect() as conn:
        items = conn.execute(select(m.item.c.name)).scalars().all()
        batches = conn.execute(text("SELECT number FROM movein_batch")).scalars().all()
    return items, batches


def test_a_row_with_no_price_names_its_row(books):
    eng, owner = books
    fields = _held(eng, owner, HEAD + "Copper Wire,,each,stock,fifo,Main Warehouse,I-001\n")
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert refused["code"] == "item_price_missing"
    assert refused["text"] == "Row 2: At what price do you usually sell Copper Wire?"
    assert _stored(eng) == ([], [])


def test_a_negative_zero_or_wrong_price_refuses(books):
    eng, owner = books
    cases = [("-5.00", "Row 2: -5.00 is negative. A price is above zero."),
             ('"12,0O"', "Row 2: 12,0O is not an amount."),
             ("0", "Row 2: price: Input should be greater than 0")]
    for number, (price, expected) in enumerate(cases, 1):
        name = f"price-{number}.csv"
        fields = _held(eng, owner, HEAD + f"Copper Wire,{price},each,service,,,I-001\n", name)
        refused = refuse(eng, owner, "import_movein_items", fields)
        assert refused["code"] == "import_row"
        assert refused["text"] == expected, price
    assert _stored(eng) == ([], [])


def test_a_quoted_price_with_a_separator_imports(books):
    eng, owner = books
    fields = _held(eng, owner, HEAD + 'Copper Wire,"1,200.00",each,service,,,I-001\n')
    _card, posted = play(eng, owner, "import_movein_items", fields)
    assert posted["data"] == {"batch": 1, "count": 1}
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.standard_rate)).scalar_one() == Decimal("1200.00")


def test_a_stock_row_with_no_valuation_refuses(books):
    eng, owner = books
    fields = _held(eng, owner, HEAD + "Copper Wire,28.00,each,stock,,Main Warehouse,I-001\n")
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: a stock item needs fifo or moving_average."
    assert _stored(eng) == ([], [])


def test_a_service_row_with_stock_fields_refuses(books):
    eng, owner = books
    expected = "Row 2: A valuation method and warehouse apply only to goods kept in stock."
    fields = _held(eng, owner, HEAD + "Fitting Service,90.00,hour,service,,Main Warehouse,I-002\n", "w.csv")
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert (refused["code"], refused["text"]) == ("import_row", expected)
    fields = _held(eng, owner, HEAD + "Fitting Service,90.00,hour,service,fifo,,I-002\n", "v.csv")
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert (refused["code"], refused["text"]) == ("import_row", expected)
    assert _stored(eng) == ([], [])


def test_an_unknown_warehouse_refuses(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    play(eng, owner, "import_movein_items", item_fields())
    fields = _held(eng, owner, HEAD + "Brass Rod,30.00,each,stock,fifo,Back Room,I-009\n", "back.csv")
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: there is no warehouse called Back Room; add it first."
    assert _stored(eng)[1] == [1]


def test_a_name_in_the_books_refuses(books):
    eng, owner = books
    play(eng, owner, "add_item", {"name": "Copper Wire", "price": "25.00", "unit": "each", "kind": "service"})
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    refused = refuse(eng, owner, "import_movein_items", item_fields())
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: Copper Wire is already an item."
    assert _stored(eng) == (["Copper Wire"], [])


def test_a_name_twice_in_the_file_refuses(books):
    eng, owner = books
    content = HEAD + ("Copper Wire,28.00,each,service,,,I-001\n"
                      "Copper Wire,30.00,each,service,,,I-002\n")
    refused = refuse(eng, owner, "import_movein_items", _held(eng, owner, content))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 3: Copper Wire appears twice in this file."
    assert _stored(eng) == ([], [])


def test_a_near_name_in_the_books_warns_and_imports(books):
    eng, owner = books
    play(eng, owner, "add_item", {"name": "Copper Wire Thick", "price": "25.00", "unit": "each",
                                  "kind": "service"})
    fields = _held(eng, owner, HEAD + "Copper Wire,28.00,each,service,,,I-001\n")
    card = door.act(eng, "import_movein_items", fields, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == ["Row 2: Copper Wire Thick is already an item; "
                                "this adds Copper Wire as another one."]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"batch": 1, "count": 1}
    assert sorted(_stored(eng)[0]) == ["Copper Wire", "Copper Wire Thick"]


def test_a_near_name_earlier_in_the_file_warns(books):
    eng, owner = books
    content = HEAD + ("Copper Wire,28.00,each,service,,,I-001\n"
                      "Copper Wire Thick,30.00,each,service,,,I-002\n")
    card = door.act(eng, "import_movein_items", _held(eng, owner, content), owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == ["Row 3: Copper Wire is already an item; "
                                "this adds Copper Wire Thick as another one."]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(_stored(eng)[0]) == ["Copper Wire", "Copper Wire Thick"]


def test_an_old_id_twice_or_taken_refuses(books):
    eng, owner = books
    twice = HEAD + ("Copper Wire,28.00,each,service,,,I-001\n"
                    "Brass Rod,30.00,each,service,,,I-001\n")
    refused = refuse(eng, owner, "import_movein_items", _held(eng, owner, twice, "twice.csv"))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 3: old id I-001 already names Copper Wire."
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    play(eng, owner, "import_movein_items", item_fields())
    taken = HEAD + "Brass Rod,30.00,each,service,,,I-001\n"
    refused = refuse(eng, owner, "import_movein_items", _held(eng, owner, taken, "taken.csv"))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: old id I-001 already names Copper Wire."
    assert _stored(eng)[1] == [1]


def test_blank_unit_and_kind_default_quietly(books):
    eng, owner = books
    fields = _held(eng, owner, HEAD + "Copper Wire,28.00,,,,,I-001\n")
    card = door.act(eng, "import_movein_items", fields, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        row = conn.execute(select(m.item.c.unit, m.item.c.kind)).one()
        assert (row[0], row[1]) == ("each", "service")


def test_kind_and_valuation_match_without_case(books):
    eng, owner = books
    fields = _held(eng, owner, HEAD + "Copper Wire,28.00,each,STOCK,FIFO,Main Warehouse,I-001\n")
    _card, posted = play(eng, owner, "import_movein_items", fields)
    assert posted["data"] == {"batch": 1, "count": 1}
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.kind)).scalar_one() == "stock"


def test_codes_are_stored_and_must_be_new(books):
    eng, owner = books
    header = "Item,Price,Unit,Kind,Code,Old ID\n"
    first = header + ("Copper Wire,28.00,each,service,BLT-1,I-001\n"
                      "Brass Rod,30.00,each,service,BLT-2,I-002\n")
    mapping = {"Item": "item", "Price": "price", "Unit": "unit", "Kind": "kind", "Code": "code",
               "Old ID": "old_id"}
    hold_csv(eng, owner["name"], "coded.csv", first)
    card = door.act(eng, "import_movein_items", item_fields("coded.csv", mapping), owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Row 2"] == "Copper Wire, 28.00 USD per each, service, code BLT-1, old id I-001"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        codes = dict(conn.execute(text("SELECT name, code FROM item")).all())
        assert codes == {"Copper Wire": "BLT-1", "Brass Rod": "BLT-2"}
    second = header + "Steel Plate,40.00,each,service,BLT-1,I-009\n"
    hold_csv(eng, owner["name"], "coded-again.csv", second)
    refused = refuse(eng, owner, "import_movein_items", item_fields("coded-again.csv", mapping))
    assert refused["code"] == "code_exists"
    assert refused["text"] == "Row 2: BLT-1 is already an item code."
    third = header + ("Steel Plate,40.00,each,service,BLT-9,I-009\n"
                      "Tin Sheet,20.00,each,service,BLT-9,I-010\n")
    hold_csv(eng, owner["name"], "coded-twice.csv", third)
    refused = refuse(eng, owner, "import_movein_items", item_fields("coded-twice.csv", mapping))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 3: BLT-9 appears twice in this file."


def test_each_stock_refusal_maps_to_its_row_text():
    from erpclaw_core.common import Refusal
    from erpclaw_move_in.items import _row_stock_refusal

    assert _row_stock_refusal(3, None, Refusal("off", "plugin_not_enabled")).message == (
        "Row 3: keeping stock is not switched on in these books.")
    assert _row_stock_refusal(3, None, Refusal("?", "valuation_method_missing")).message == (
        "Row 3: a stock item needs fifo or moving_average.")
    assert _row_stock_refusal(3, "Back Room", Refusal("?", "warehouse_unknown")).message == (
        "Row 3: there is no warehouse called Back Room; add it first.")
    ambiguous = Refusal("?", "warehouse_ambiguous", options=["Main Warehouse", "Back Room"])
    assert _row_stock_refusal(3, None, ambiguous).message == "Row 3: which warehouse? Main Warehouse, Back Room."
    assert _row_stock_refusal(2, None, Refusal("Lot tracked goods need a lot.", "lot_required")).code == "import_row"
    assert _row_stock_refusal(2, None, Refusal("Lot tracked goods need a lot.", "lot_required")).message == (
        "Row 2: Lot tracked goods need a lot.")
