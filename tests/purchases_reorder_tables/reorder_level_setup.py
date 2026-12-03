"""Shared setup for the reorder level tests: fresh ids and valid rows.

The demo books give the company and the items; a supplier is added
through the door; the warehouse id is plain text with no key, so a
fresh id stands in. New rows are written with the owner connection,
since no card writes them yet; each insert passes the table checks
and the branch triggers.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import new_id

STARK = "Stark Manufacturing"
CREATED = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def company(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.company).where(
            m.company.c.name == STARK)).mappings().one())


def supplier(engine, name: str = "Elm Bearing Foundry") -> dict:
    owner = door.person(engine)
    card = door.act(engine, "add_supplier", {"name": name}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.party).where(
            m.party.c.company_id == cid, m.party.c.name == name)).mappings().one())


def item(engine, name: str = "Copper Wire") -> dict:
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.item).where(
            m.item.c.company_id == cid, m.item.c.name == name)).mappings().one())


def level_row(cid: str, iid: str, wid: str, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "item_id": iid, "warehouse_id": wid,
           "level": "20", "reorder_qty": "50", "max_qty": None, "multiple": None,
           "demand_days": None, "demand_factor": 100, "supplier_id": None,
           "operation_key": new_id(), "created_by": "owner", "created_at": CREATED}
    row.update(over)
    return row
