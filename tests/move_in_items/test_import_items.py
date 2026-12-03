"""An items file on new books: the card, the approval, and what it stores.

The three-row file names the unit and the kind of each row, so the card shows
no filled-in pair. Approving it makes Main Warehouse once, adds two stock
items with nothing on hand and one service, and records the file as one batch.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.db import metadata
from erpclaw_stock import tables as st
from move_in_items_fixtures import (ITEM_MAP, ITEMS_CSV, ITEMS_FILE, card_lines, fresh_books, hold_csv,
                              item_fields, play, refuse)


@pytest.fixture
def books(monkeypatch):
    with fresh_books(monkeypatch) as pair:
        yield pair


def test_the_card_shows_the_map_and_each_row(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    card = door.act(eng, "import_movein_items", item_fields(), owner)
    assert card["kind"] == "card", card
    assert card["action"] == "import_movein_items"
    assert card["title"] == "Import items from a file"
    assert card["currency"] == "USD"
    lines = dict(card_lines(card))
    assert lines["Company"] == "Harborlight Trading"
    assert lines["File"] == ITEMS_FILE
    assert lines["Kind"] == "items"
    assert lines["Source"] == "spreadsheet"
    assert lines["Column map"] == ("Item to item, Price to price, Unit to unit, Kind to kind, "
                                   "Valuation to valuation, Warehouse to warehouse, Old ID to old_id")
    assert lines["Rows"] == "3 rows"
    assert lines["Row 2"] == "Copper Wire, 28.00 USD per each, stock (FIFO) in Main Warehouse, old id I-001"
    assert lines["Row 3"] == "Fitting Service, 90.00 USD per hour, service, old id I-002"
    assert lines["Row 4"] == ("Motor Housing Unit, 120.00 USD per each, stock (Moving average) in Main Warehouse, "
                              "old id I-003")
    assert lines["Warehouse"] == "Create Main Warehouse as the company's default warehouse"
    amounts = {row["label"]: row["amounts"] for row in card["rows"]}
    assert amounts["Row 2"] == ["28.00"]
    assert amounts["Row 3"] == ["90.00"]
    assert amounts["Row 4"] == ["120.00"]
    assert card["warnings"] == []
    assert card["books"] == [{"text": "Nothing is posted. Stock: none yet; import opening stock or receive it.",
                              "amount": None}]
    assert card["filled_in"] == []


def test_approving_adds_the_items_and_links_the_old_ids(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    _card, posted = play(eng, owner, "import_movein_items", item_fields())
    assert posted["data"] == {"batch": 1, "count": 3}
    assert posted["text"] == "Imported 3 items from opening-items.csv as batch 1."
    assert posted["ledger"] == []
    assert posted["amounts"] == []
    with eng.connect() as conn:
        items = conn.execute(select(m.item.c.name, m.item.c.unit, m.item.c.standard_rate, m.item.c.kind).order_by(
            m.item.c.name)).all()
        assert [(r[0], r[1], r[2], r[3]) for r in items] == [
            ("Copper Wire", "each", Decimal("28.00"), "stock"),
            ("Fitting Service", "hour", Decimal("90.00"), "service"),
            ("Motor Housing Unit", "each", Decimal("120.00"), "stock")]
        houses = conn.execute(select(st.warehouse)).mappings().all()
        assert len(houses) == 1
        assert (houses[0]["name"], houses[0]["is_default"]) == ("Main Warehouse", True)
        by_name = {r.name: r.id for r in conn.execute(select(m.item.c.id, m.item.c.name)).all()}
        stocked = {r["item_id"]: (r["method"], r["default_warehouse_id"])
                    for r in conn.execute(select(st.stock_item)).mappings()}
        assert stocked == {by_name["Copper Wire"]: ("fifo", houses[0]["id"]),
                            by_name["Motor Housing Unit"]: ("moving_average", houses[0]["id"])}
        assert conn.execute(select(st.head.c.id)).all() == []
        refs = conn.execute(select(m.external_ref.c.external_system, m.external_ref.c.object_type,
                                   m.external_ref.c.external_id, m.external_ref.c.local_id).order_by(
            m.external_ref.c.external_id)).all()
        assert [(r[0], r[1], r[2]) for r in refs] == [("spreadsheet", "item", "I-001"),
                                                     ("spreadsheet", "item", "I-002"),
                                                     ("spreadsheet", "item", "I-003")]
        assert {r[3] for r in refs} == {by_name["Copper Wire"], by_name["Fitting Service"],
                                        by_name["Motor Housing Unit"]}
        assert conn.execute(select(m.external_ref.c.local_id).where(
            m.external_ref.c.external_id == "I-001")).scalar_one() == by_name["Copper Wire"]


def test_the_batch_and_its_rows_are_recorded(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    card, posted = play(eng, owner, "import_movein_items", item_fields())
    assert posted["data"] == {"batch": 1, "count": 3}
    batch = metadata.tables["movein_batch"]
    brow = metadata.tables["movein_row"]
    with eng.connect() as conn:
        key = conn.execute(select(m.approval.c.operation_key).where(m.approval.c.id == card["card_id"])).scalar_one()
        rows = conn.execute(select(batch)).mappings().all()
        assert len(rows) == 1
        row = dict(rows[0])
        assert row["number"] == 1
        assert row["kind"] == "items"
        assert row["file_name"] == ITEMS_FILE
        assert row["file_sha256"] == hashlib.sha256(ITEMS_CSV.encode()).hexdigest()
        assert row["source"] == "spreadsheet"
        assert json.loads(row["column_map"]) == ITEM_MAP
        assert (row["row_count"], row["object_count"]) == (3, 3)
        assert row["total"] is None
        assert row["batch_date"].isoformat() == "2026-02-15"
        assert row["state"] == "committed"
        assert row["created_by"] == "owner"
        assert row["operation_key"] == key
        lines = conn.execute(select(brow).order_by(brow.c.row_no)).mappings().all()
        assert [(r["row_no"], r["old_ref"], r["local_kind"], r["label"]) for r in lines] == [
            (2, "I-001", "item", "Copper Wire"), (3, "I-002", "item", "Fitting Service"),
            (4, "I-003", "item", "Motor Housing Unit")]
        assert all(r["batch_id"] == row["id"] for r in lines)
        names = dict(conn.execute(select(m.item.c.id, m.item.c.name)).all())
        assert [names[r["local_id"]] for r in lines] == ["Copper Wire", "Fitting Service", "Motor Housing Unit"]
        audits = conn.execute(select(m.audit_log.c.action, m.audit_log.c.document_type, m.audit_log.c.detail).where(
            m.audit_log.c.action == "add_item").order_by(m.audit_log.c.at)).all()
        assert [(a[0], a[1], json.loads(a[2])) for a in audits] == [
            ("add_item", "item", {"kind": "stock", "name": "Copper Wire", "price": "28.00", "unit": "each"}),
            ("add_item", "item", {"kind": "service", "name": "Fitting Service", "price": "90.00", "unit": "hour"}),
            ("add_item", "item", {"kind": "stock", "name": "Motor Housing Unit", "price": "120.00",
                                  "unit": "each"})]


def test_listing_after_the_import_shows_the_rates(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    play(eng, owner, "import_movein_items", item_fields())
    listed = door.act(eng, "list_items", {}, owner)
    assert listed["kind"] == "read", listed
    assert listed["data"] == {"count": 3, "page": 1}
    assert [(a["what"], a["of"], a["value"]) for a in listed["amounts"]] == [
        ("rate", "Copper Wire", "28.00"), ("rate", "Fitting Service", "90.00"),
        ("rate", "Motor Housing Unit", "120.00")]


def test_the_same_bytes_import_once(books):
    eng, owner = books
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    play(eng, owner, "import_movein_items", item_fields())
    again = refuse(eng, owner, "import_movein_items", item_fields())
    assert again["code"] == "file_already_imported"
    assert again["text"] == "opening-items.csv was already imported as batch 1."
    batch = metadata.tables["movein_batch"]
    with eng.connect() as conn:
        assert conn.execute(select(batch.c.number)).scalars().all() == [1]
