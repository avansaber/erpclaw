"""Shared books and door helpers for the goods-receipt tests. This module holds no tests.

Made-up books with the test mark, one supplier, and stock items added through
the door; small helpers to play a receipt through the door, through the books
server's tool call, and to read the schema the model sees.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
from pathlib import Path

from mcp import Client

from conftest import add_missing_columns, drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.plugins import REGISTRY, load_plugins

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
WAREHOUSE = "Main Warehouse"

COMPANY_FIELDS = {
    "name": "Receipt Test Co", "currency": "USD",
    "fiscal_year_start_month": 1, "date_order": "MDY",
    "time_zone": "UTC", "books_start": "2025-01-01"}

_HELPERS = Path(__file__).resolve().parents[1] / "books_server" / "test_books_server_helpers.py"
_spec = importlib.util.spec_from_file_location("receipt_bs_helpers", _HELPERS)
_bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bs)


@contextlib.contextmanager
def books_ctx(monkeypatch):
    """Made-up books with the test mark, the company and one supplier. Today is 2026-11-15."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", dict(COMPANY_FIELDS), owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def add_stock_item(eng, owner, name, unit="each", price="10.00", method="fifo"):
    """A stock item through the door, kept in stock from its first day."""
    card = door.act(eng, "add_item", {"name": name, "price": price, "unit": unit,
                                      "kind": "stock", "valuation_method": method}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def play(eng, owner, fields):
    """A receipt through the door: the card and the posted answer, both asserted."""
    card = door.act(eng, "record_goods_received", dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refuse(eng, owner, fields):
    """A receipt refused through the door, asserted."""
    out = door.act(eng, "record_goods_received", dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def rows(card):
    return {row["label"]: row for row in card["rows"]}


def filled_map(card):
    return {entry["field"]: entry["value"] for entry in card.get("filled_in", [])}


def offered_line_schema():
    """The receipt line's schema as the model sees it."""
    load_plugins()
    parameters = REGISTRY.contracts["record_goods_received"].tool_schema()["function"]["parameters"]
    return parameters["properties"]["lines"]["items"]


def mcp_schemas(eng, owner):
    """Every offered tool schema over the books server, by action name."""

    async def scenario():
        built = _bs.build_open(eng, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        return {tool.name: tool.input_schema for tool in listed.tools}

    return asyncio.run(scenario())


def mcp_refuse(eng, owner, fields, session):
    """A receipt refused through the books server's tool call."""

    async def scenario():
        built = _bs.build_open(eng, owner)
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=_bs.Elicitation("accept")) as client:
            result = await client.call_tool("record_goods_received", dict(fields),
                                            meta=_bs.meta(session))
        return _bs.tool_payload(result)

    out = asyncio.run(scenario())
    assert out["kind"] == "refusal", out
    return out


SCHEMA_DDL = [
    # The item marks, owned by the core schema where it carries them.
    "ALTER TABLE item ADD COLUMN IF NOT EXISTS lot_tracked BOOLEAN NOT NULL DEFAULT false",
    "ALTER TABLE item ADD COLUMN IF NOT EXISTS lot_required_on VARCHAR(8) NOT NULL DEFAULT 'none'",
    "ALTER TABLE item ADD COLUMN IF NOT EXISTS shelf_life_days INTEGER",
    "ALTER TABLE item ADD COLUMN IF NOT EXISTS min_shelf_life_days INTEGER",
    "ALTER TABLE item ADD COLUMN IF NOT EXISTS serial_tracked BOOLEAN NOT NULL DEFAULT false",
    # The entry details, owned by the stock tables where they carry them.
    "ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS lot_id VARCHAR(36)",
    "ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS serial_id VARCHAR(36)",
    "ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS unit VARCHAR(20)",
    "ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS unit_qty VARCHAR(40)",
    """CREATE TABLE IF NOT EXISTS stock_lot (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        item_id VARCHAR(36) NOT NULL,
        number VARCHAR(60) NOT NULL,
        expiry_date DATE,
        created_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT uq_stock_lot_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_stock_lot_number UNIQUE (company_id, item_id, number),
        CONSTRAINT ck_stock_lot_number CHECK (number <> ''),
        CONSTRAINT fk_stock_lot_item FOREIGN KEY (company_id, item_id)
            REFERENCES item(company_id, id))""",
    """CREATE TABLE IF NOT EXISTS stock_serial (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        item_id VARCHAR(36) NOT NULL,
        number VARCHAR(60) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT fk_stock_serial_item FOREIGN KEY (company_id, item_id)
            REFERENCES item(company_id, id),
        CONSTRAINT uq_stock_serial_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_stock_serial_number UNIQUE (company_id, item_id, number),
        CONSTRAINT ck_stock_serial_number CHECK (number <> ''))""",
    """CREATE TABLE IF NOT EXISTS stock_barcode (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        code VARCHAR(64) NOT NULL,
        kind VARCHAR(10) NOT NULL,
        item_id VARCHAR(36) NOT NULL,
        unit VARCHAR(20),
        created_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT uq_stock_barcode_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_stock_barcode_code UNIQUE (company_id, code),
        CONSTRAINT ck_stock_barcode_kind
            CHECK (kind in ('EAN-13', 'EAN-8', 'UPC-A', 'CODE-39', 'plain')),
        CONSTRAINT fk_stock_barcode_item FOREIGN KEY (company_id, item_id)
            REFERENCES item(company_id, id))""",
    """CREATE TABLE IF NOT EXISTS uom (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        name VARCHAR(20) NOT NULL,
        category VARCHAR(20) NOT NULL,
        factor VARCHAR(40) NOT NULL,
        rounding INTEGER NOT NULL DEFAULT 2,
        CONSTRAINT uq_uom_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_uom_name UNIQUE (company_id, name))""",
]


def ensure_extended_schema(eng):
    """The lot, serial, barcode and unit columns and tables the tests read and write, each made only when
    missing, so the same setup runs on books with and without the tables that carry them."""
    import re

    from sqlalchemy import text

    adds = []
    creates = []
    for statement in SCHEMA_DDL:
        match = re.match(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+) (.+)", statement, re.DOTALL)
        if match:
            adds.append((match.group(1), match.group(2), match.group(3)))
        else:
            creates.append(statement)
    with eng.begin() as conn:
        add_missing_columns(conn, adds)
        for statement in creates:
            conn.execute(text(statement))


def company_id(eng):
    from sqlalchemy import text

    with eng.connect() as conn:
        return conn.execute(text("SELECT id FROM company")).scalar_one()


def item_id(eng, name):
    from sqlalchemy import text

    with eng.connect() as conn:
        return conn.execute(text("SELECT id FROM item WHERE company_id = :c AND name = :n"),
                            {"c": company_id(eng), "n": name}).scalar_one()


def mark_item(eng, name, lot_tracked=None, lot_required_on=None, shelf_life_days=None,
              min_shelf_life_days=None, serial_tracked=None):
    """The item's tracking marks, as the item card writes them once it carries them."""
    from sqlalchemy import text

    sets, args = [], {"c": company_id(eng), "n": name}
    for column, value in (("lot_tracked", lot_tracked), ("lot_required_on", lot_required_on),
                          ("shelf_life_days", shelf_life_days),
                          ("min_shelf_life_days", min_shelf_life_days),
                          ("serial_tracked", serial_tracked)):
        if value is not None:
            sets.append(f"{column} = :{column}")
            args[column] = value
    assert sets
    with eng.begin() as conn:
        conn.execute(text(f"UPDATE item SET {', '.join(sets)} WHERE company_id = :c AND name = :n"), args)


def add_unit_row(eng, name, category, factor):
    """One unit row, as the unit card writes it."""
    from sqlalchemy import text

    from erpclaw_core.common import new_id

    with eng.begin() as conn:
        conn.execute(text("INSERT INTO uom (id, company_id, name, category, factor, rounding) "
                           "VALUES (:i, :c, :n, :g, :f, 2)"),
                     {"i": new_id(), "c": company_id(eng), "n": name, "g": category, "f": factor})


def add_barcode_row(eng, code, kind, item, unit=None):
    """One barcode row, as the barcode card writes it."""
    from sqlalchemy import text

    from erpclaw_core.common import new_id
    from erpclaw_core.common import now

    with eng.begin() as conn:
        conn.execute(text("INSERT INTO stock_barcode (id, company_id, code, kind, item_id, unit, created_at) "
                           "VALUES (:i, :c, :code, :kind, :item, :unit, :at)"),
                     {"i": new_id(), "c": company_id(eng), "code": code, "kind": kind,
                      "item": item_id(eng, item), "unit": unit, "at": now()})


def entry_rows(eng):
    """Every stock ledger entry in sequence order, with the detail columns the books hold."""
    from sqlalchemy import column, inspect, select, table

    with eng.connect() as conn:
        have = {c["name"] for c in inspect(conn).get_columns("stock_ledger_entry")}
    names = ["id", "company_id", "item_id", "warehouse_id", "direction", "qty", "value", "seq",
             "voucher_type", "voucher_id", "line_no", "against_entry_id", "reverses_entry_id"]
    names += [name for name in ("lot_id", "serial_id", "unit", "unit_qty") if name in have]
    ent = table("stock_ledger_entry", *[column(name) for name in names])
    with eng.connect() as conn:
        rows = conn.execute(select(ent).where(
            ent.c.company_id == company_id(eng)).order_by(ent.c.seq)).mappings().all()
    return [dict(row) for row in rows]


def lot_rows(eng):
    """Every lot row, or none while the books have no lot table."""
    from sqlalchemy import Date, column, inspect, select, table

    with eng.connect() as conn:
        if not inspect(conn).has_table("stock_lot"):
            return []
    lots = table("stock_lot", column("id"), column("company_id"), column("item_id"), column("number"),
                 column("expiry_date", Date))
    with eng.connect() as conn:
        rows = conn.execute(select(lots).where(
            lots.c.company_id == company_id(eng))).mappings().all()
    return [dict(row) for row in rows]


def serial_rows(eng):
    """Every serial row, or none while the books have no serial table."""
    from sqlalchemy import column, inspect, select, table

    with eng.connect() as conn:
        if not inspect(conn).has_table("stock_serial"):
            return []
    serials = table("stock_serial", column("id"), column("company_id"), column("item_id"),
                    column("number"))
    with eng.connect() as conn:
        rows = conn.execute(select(serials).where(
            serials.c.company_id == company_id(eng))).mappings().all()
    return [dict(row) for row in rows]


def mcp_post(eng, owner, fields, session):
    """A receipt posted through the books server's tool call: the call waits for
    the card, the person answers yes on the page, and the call returns posted."""

    async def scenario():
        built = _bs.build_open(eng, owner)
        elicit = _bs.Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "record_goods_received", dict(fields), meta=_bs.meta(session)))
            await _bs.wait_for(lambda: elicit.requests)
            shown = _bs.newest_card(built, session)
            status, answered = await _bs.asgi_json(
                built.app, "POST", f"/api/cards/{shown.page_token}/yes", {"version": shown.version})
            assert status == 200, (status, answered)
            return _bs.tool_payload(await task)

    out = asyncio.run(scenario())
    assert out["kind"] == "posted", out
    return out
