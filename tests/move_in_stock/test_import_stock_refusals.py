"""The opening-stock file refused: a bad third row, stock by hand first, a locked
start, and the card with the stock plugin off.
"""
from __future__ import annotations

import calendar

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.plugins import REGISTRY, disable_plugin

from move_in_stock_helpers import add_stock_item, fresh, hold_csv, post  # noqa: F401

HEADER = b"Item,Warehouse,Qty,Rate\n"
COLUMN_MAP = {"Item": "item", "Warehouse": "warehouse", "Qty": "quantity", "Rate": "rate"}


def _act(engine, owner, name="rows.csv"):
    return door.act(engine, "import_movein_stock",
                    {"file": name, "source": "spreadsheet", "column_map": COLUMN_MAP}, owner)


def _batch_count(engine) -> int:
    with engine.connect() as conn:
        batch = metadata.tables["movein_batch"]
        return len(conn.execute(select(batch.c.id).where(
            batch.c.company_id == company_ctx(conn).company_id)).all())


def _with_two_good_rows_and(body: bytes) -> bytes:
    return HEADER + b"Copper Wire,Main Warehouse,100,15.00\n" + body


@pytest.mark.parametrize("body, words", [
    (b"Ghost Item,Main Warehouse,1,10.00\n", "I can't find a item called 'Ghost Item'."),
    (b"Circuit Board,Main Warehouse,1,10.00\n",
     "Circuit Board is a service item, so it cannot have opening stock."),
    (b"Copper Wire,Main Warehouse,2,15.00\n",
     "Copper Wire in Main Warehouse appears twice in that opening stock; give one figure for it."),
])
def test_a_bad_third_row_is_refused_with_its_row(fresh, body, words):
    engine, owner = fresh
    add_stock_item(engine, owner)
    post(engine, owner, "add_item", {"name": "Circuit Board", "unit": "each", "price": "45.00"})
    hold_csv(engine, owner["name"], "rows.csv", _with_two_good_rows_and(body))
    refused = _act(engine, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "import_row"
    assert refused["text"] == f"Row 3: {words}"
    assert _batch_count(engine) == 0


def test_a_file_after_stock_by_hand_is_refused(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    post(engine, owner, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "10", "rate": "15.00"}]})
    hold_csv(engine, owner["name"], "stock.csv",
               HEADER + b"Copper Wire,Main Warehouse,100,15.00\n")
    refused = _act(engine, owner, "stock.csv")
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "open_items_by_opening"
    assert refused["text"] == ("The opening position already holds stock; "
                               "import the rest by hand or wipe the books first.")
    assert _batch_count(engine) == 0


def test_a_locked_start_is_refused(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    with engine.connect() as conn:
        start = conn.execute(select(m.fiscal_year.c.start_date).order_by(
            m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).scalar_one()
    last = calendar.monthrange(start.year, start.month)[1]
    post(engine, owner, "lock_periods", {"through": start.replace(day=last).isoformat()})
    hold_csv(engine, owner["name"], "stock.csv",
               HEADER + b"Copper Wire,Main Warehouse,100,15.00\n")
    refused = _act(engine, owner, "stock.csv")
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "opening_period_closed"
    assert _batch_count(engine) == 0


def test_with_stock_off_the_card_is_refused(fresh):
    engine, owner = fresh
    add_stock_item(engine, owner)
    hold_csv(engine, owner["name"], "stock.csv",
               HEADER + b"Copper Wire,Main Warehouse,100,15.00\n")
    with engine.begin() as conn:
        disable_plugin(conn, "warehouse")
        disable_plugin(conn, "manufacturing")
        disable_plugin(conn, "stock")
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["import_movein_stock"],
                          {"file": "stock.csv", "source": "spreadsheet", "column_map": COLUMN_MAP})
    assert caught.value.code == "plugin_not_enabled"
    assert _batch_count(engine) == 0
