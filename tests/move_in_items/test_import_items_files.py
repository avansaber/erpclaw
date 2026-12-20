"""The file around the rows: the map, the parse, the hold, and stock switched off.

A bad map refuses before any row is read; an unreadable file refuses before
the map. With stock off, a stock row refuses and a file of services imports.
"""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from move_in_items_fixtures import (ITEM_MAP, ITEMS_CSV, ITEMS_FILE, fresh_books, hold_csv, hold_pdf, item_fields, play,
                              refuse)


@pytest.fixture
def books(monkeypatch):
    with fresh_books(monkeypatch) as pair:
        yield pair


HEAD = "Item,Price,Unit,Kind,Valuation,Warehouse,Old ID\n"


def test_each_map_refusal_in_its_order(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    cases = [
        ({**ITEM_MAP, "Nope": "email"},
         "Row 1 has no column Nope; the map names columns that the file lacks."),
        ({"Item": "bogus"},
         "bogus is not a field of a items file. The fields are: item, price, unit, kind, valuation, warehouse, "
         "code, old_id."),
        ({"Item": "item", "Price": "item"},
         "Two columns map to item: Item and Price."),
        ({"Item": "item"},
         "The map names no column for price; a items file needs it."),
        ({"Nope": "bogus"},
         "Row 1 has no column Nope; the map names columns that the file lacks."),
    ]
    for number, (mapping, expected) in enumerate(cases):
        refused = refuse(eng, owner, "import_movein_items", item_fields(ITEMS_FILE, mapping))
        assert refused["code"] == "import_map_unknown", number
        assert refused["text"] == expected, number
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.name)).all() == []


def test_a_file_with_no_rows_refuses(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "blank.csv", HEAD)
    refused = refuse(eng, owner, "import_movein_items", item_fields("blank.csv"))
    assert refused["code"] == "import_blank_file"
    assert refused["text"] == "The file holds no rows."


def test_a_file_over_the_caps_refuses(books):
    eng, owner = books
    many = HEAD + "".join(f"Item {n},1.00,each,service,,,O-{n}\n" for n in range(501))
    hold_csv(eng, owner["name"], "many.csv", many)
    refused = refuse(eng, owner, "import_movein_items", item_fields("many.csv"))
    assert refused["code"] == "import_too_many"
    assert refused["text"] == "That file holds 501 rows. Split it into parts of at most 500 rows."
    big = HEAD + "Copper Wire,28.00,each,service,,,I-001\n" + ("# padding to pass the size cap\n" * 8000)
    assert len(big.encode()) > 200_000
    hold_csv(eng, owner["name"], "big.csv", big)
    refused = refuse(eng, owner, "import_movein_items", item_fields("big.csv"))
    assert refused["code"] == "import_too_large"
    assert refused["text"] == "That file is over 200 KB. Split it into parts of at most 500 rows."
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.name)).all() == []


def test_a_file_twice_in_the_header_refuses(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "dup.csv", "Item,Price,Item\nCopper Wire,28.00,Copper Wire\n")
    refused = refuse(eng, owner, "import_movein_items", item_fields("dup.csv"))
    assert refused["code"] == "import_map_unknown"
    assert refused["text"] == "Row 1 holds the column Item twice; rename one and drop the file again."


def test_a_held_file_of_another_type_refuses(books):
    eng, owner = books
    hold_pdf(eng, owner["name"], "scan.pdf")
    refused = refuse(eng, owner, "import_movein_items", item_fields("scan.pdf"))
    assert refused["code"] == "import_format_unknown"
    assert refused["text"] == "ERPClaw imports CSV files. Save the spreadsheet as CSV and drop it again."


def test_an_unknown_name_lists_the_held_names(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    refused = refuse(eng, owner, "import_movein_items", item_fields("missing.csv"))
    assert refused["code"] == "upload_unknown"
    assert refused["choices"] == [{"label": ITEMS_FILE}]


def test_two_files_of_one_name_read_the_newest(books):
    eng, owner = books
    first = hold_csv(eng, owner["name"], "fixed.csv", HEAD)
    hold_csv(eng, owner["name"], "fixed.csv", HEAD + "Copper Wire,28.00,each,service,,,I-001\n")
    with eng.begin() as conn:
        created = conn.execute(select(m.upload.c.created_at).where(m.upload.c.id == first["id"])).scalar_one()
        conn.execute(m.upload.update().where(m.upload.c.id == first["id"])
                     .values(created_at=created - dt.timedelta(hours=1)))
    _card, posted = play(eng, owner, "import_movein_items", item_fields("fixed.csv"))
    assert posted["data"] == {"batch": 1, "count": 1}
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.name)).scalars().all() == ["Copper Wire"]


def test_columns_the_map_leaves_out_are_named(books):
    eng, owner = books
    content = "Item,Price,Notes\nCopper Wire,28.00,from the old system\n"
    hold_csv(eng, owner["name"], "notes.csv", content)
    mapping = {"Item": "item", "Price": "price"}
    card = door.act(eng, "import_movein_items", item_fields("notes.csv", mapping), owner)
    assert card["kind"] == "card", card
    lines = {row["label"]: row["value"] for row in card["rows"]}
    assert lines["Column map"] == "Item to item, Price to price; not used: Notes"


def test_a_tab_file_with_a_mark_imports(books):
    eng, owner = books
    content = "\ufeffItem\tPrice\nCopper Wire\t28.00\n"
    hold_csv(eng, owner["name"], "tab.csv", content)
    _card, posted = play(eng, owner, "import_movein_items",
                         item_fields("tab.csv", {"Item": "item", "Price": "price"}))
    assert posted["data"] == {"batch": 1, "count": 1}


def test_with_stock_off_a_stock_row_refuses_and_services_import(books):
    eng, owner = books
    with eng.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "stock").values(status="disabled"))
    stock = HEAD + "Copper Wire,28.00,each,stock,fifo,Main Warehouse,I-001\n"
    hold_csv(eng, owner["name"], "stock.csv", stock)
    refused = refuse(eng, owner, "import_movein_items", item_fields("stock.csv"))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: keeping stock is not switched on in these books."
    services = HEAD + "Fitting Service,90.00,hour,service,,,I-002\n"
    hold_csv(eng, owner["name"], "services.csv", services)
    card = door.act(eng, "import_movein_items", item_fields("services.csv"), owner)
    assert card["kind"] == "card", card
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"batch": 1, "count": 1}
    with eng.connect() as conn:
        assert conn.execute(select(m.item.c.name, m.item.c.kind)).all() == [("Fitting Service", "service")]


def test_no_name_with_two_warehouses_asks_which(books):
    from erpclaw_core import ledger
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock_service

    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    play(eng, owner, "import_movein_items", item_fields())
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        account = ledger.account_by_type(ctx, "stock")["id"]
        stock_service.create_warehouse(ctx, "Back Room", account, default=False)
    content = HEAD + "Brass Rod,30.00,each,stock,fifo,,I-009\n"
    hold_csv(eng, owner["name"], "nowhere.csv", content)
    refused = refuse(eng, owner, "import_movein_items", item_fields("nowhere.csv"))
    assert refused["code"] == "import_row"
    assert refused["text"] == "Row 2: which warehouse? Main Warehouse, Back Room."
