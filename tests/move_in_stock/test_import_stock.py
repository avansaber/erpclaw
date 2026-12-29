"""Opening stock from a file: the card, the posting against Temporary Opening,
the batch, and what is on hand afterwards.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock_service
from erpclaw_stock import tables as stock_tables

from move_in_stock_helpers import add_stock_item, fresh, hold_csv, post  # noqa: F401

STOCK_CSV = b"Item,Warehouse,Qty,Rate\nCopper Wire,Main Warehouse,100,15.00\n"
COLUMN_MAP = {"Item": "item", "Warehouse": "warehouse", "Qty": "quantity", "Rate": "rate"}


def _act(engine, owner, **fields):
    args = {"file": "stock.csv", "source": "spreadsheet", "column_map": COLUMN_MAP}
    args.update(fields)
    return door.act(engine, "import_movein_stock", args, owner)


def _books_start(engine) -> date:
    with engine.connect() as conn:
        return conn.execute(select(m.fiscal_year.c.start_date).order_by(
            m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).scalar_one()


def test_card_and_posting(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    hold_csv(engine, owner["name"], "stock.csv", STOCK_CSV)
    card = _act(engine, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row for row in card["rows"]}
    assert rows["Total"]["amounts"] == ["1500.00"]
    assert rows["Row 2"]["amounts"] == ["15.00", "1500.00"]
    assert rows["Row 2"]["value"] == \
        "Copper Wire: 100 each in Main Warehouse at 15.00 USD: 1,500.00 USD"
    assert [entry["amount"] for entry in card["books"]] == ["1500.00", "1500.00"]
    assert card["filled_in"] == []
    start = _books_start(engine)
    assert rows["Posting"]["value"] == (
        f"The stock posts on {start.day} {start:%b %Y} against 1910 Temporary Opening; "
        "the balances file's stock row is checked against it.")
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    number = done["data"]["number"]
    assert done["data"] == {"batch": 1, "count": 1, "total": "1500.00", "number": number}
    assert done["text"] == (
        f"Imported opening stock from stock.csv as batch 1: {number}, 1,500.00 USD.")
    assert done["amounts"] == [{"what": "value", "of": number, "value": "1500.00", "currency": "USD"}]
    (posting,) = done["ledger"]
    assert posting["voucher_type"] == "stock_opening"
    assert posting["date"] == start.isoformat()
    assert posting["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit", "amount": "1500.00", "party": None},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "1500.00",
         "party": None}]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        warehouse_id = conn.execute(select(stock_tables.warehouse.c.id).where(
            stock_tables.warehouse.c.company_id == ctx.company_id,
            stock_tables.warehouse.c.name == "Main Warehouse")).scalar_one()
        assert stock_service.on_hand(ctx, item_id, warehouse_id) == (Decimal("100"), Decimal("1500.00"))
        batch = metadata.tables["movein_batch"]
        kept = conn.execute(select(batch).where(batch.c.company_id == ctx.company_id)).mappings().all()
        assert [(row["number"], row["kind"], row["file_name"], row["total"]) for row in kept] == [
            (1, "stock", "stock.csv", "1500.00")]
        row_table = metadata.tables["movein_row"]
        kept_rows = conn.execute(select(row_table).where(
            row_table.c.batch_id == kept[0]["id"]).order_by(row_table.c.row_no)).mappings().all()
        assert [(row["row_no"], row["local_kind"], row["label"]) for row in kept_rows] == [
            (2, "stock", "Copper Wire in Main Warehouse")]


def test_card_states_the_file_value_for_approval(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    hold_csv(engine, owner["name"], "stock.csv", STOCK_CSV)
    card = approvals.propose(engine, REGISTRY.contracts["import_movein_stock"],
                             {"file": "stock.csv", "source": "spreadsheet", "column_map": COLUMN_MAP})
    assert card.status == "card", card.text
    assert card.card["needs"] == {"amount": "1500.00"}


def test_three_rows_total_on_one_card(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    add_stock_item(engine, owner, name="Circuit Board", price="45.00")
    add_stock_item(engine, owner, name="Motor Housing Unit", price="120.00")
    hold_csv(engine, owner["name"], "stock.csv",
             b"Item,Warehouse,Qty,Rate\n"
             b"Copper Wire,Main Warehouse,100,15.00\n"
             b"Circuit Board,Main Warehouse,4,45.00\n"
             b"Motor Housing Unit,Main Warehouse,2,120.00\n")
    card = door.act(engine, "import_movein_stock",
                    {"file": "stock.csv", "source": "spreadsheet", "column_map": COLUMN_MAP}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row for row in card["rows"]}
    assert rows["Total"]["amounts"] == ["1920.00"]
    assert rows["Row 2"]["amounts"] == ["15.00", "1500.00"]
    assert rows["Row 3"]["amounts"] == ["45.00", "180.00"]
    assert rows["Row 4"]["amounts"] == ["120.00", "240.00"]
    assert [entry["amount"] for entry in card["books"]] == ["1920.00", "1920.00"]
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"]["total"] == "1920.00"
    assert done["data"]["count"] == 3


def test_second_import_of_the_same_bytes_is_refused(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    hold_csv(engine, owner["name"], "stock.csv", STOCK_CSV)
    post(engine, owner, "import_movein_stock",
         {"file": "stock.csv", "source": "spreadsheet", "column_map": COLUMN_MAP})
    hold_csv(engine, owner["name"], "stock.csv", STOCK_CSV)
    again = _act(engine, owner)
    assert again["kind"] == "refusal", again
    assert again["code"] == "file_already_imported"
    assert again["text"] == "stock.csv was already imported as batch 1."
