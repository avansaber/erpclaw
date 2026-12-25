"""The expiry watch: the lots on hand that expire soon or have expired.

A read service for the daily line: the lots still held whose expiry date is within thirty days of the given date
or has passed, with their warehouse and quantity. It reads the stock tables only and makes no outside call.
"""
from __future__ import annotations

import datetime as dt
from datetime import timedelta

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core import models as m
from erpclaw_core.declarations import DueWork
from erpclaw_core.money import fmt_qty

from . import service as s
from .lots import lots_on_hand

WINDOW_DAYS = 30


class DueWorkIn(ServiceModel):
    date: dt.date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def _held_lots(ctx: Ctx) -> list[dict]:
    """Each lot still held in a warehouse: its lot row, warehouse, item and quantity on hand, oldest expiry
    first. Quantities come from the lots on hand of each pair."""
    warehouses = {w["id"]: w for w in s.warehouses(ctx)}
    rows = []
    for h in s.stock_heads(ctx):
        if h["qty"] <= 0 or h["warehouse_id"] not in warehouses:
            continue
        for hand in lots_on_hand(ctx, h["item_id"], h["warehouse_id"], valued=False):
            if hand.qty <= 0:
                continue
            lot = {"id": hand.lot_id, "number": hand.number, "expiry_date": hand.expiry,
                   "item_id": h["item_id"]}
            rows.append({"lot": lot, "warehouse": warehouses[h["warehouse_id"]], "qty": hand.qty})
    rows.sort(key=lambda r: (r["lot"]["expiry_date"] or dt.date.max, r["lot"]["number"] or "",
                             r["warehouse"]["position"]))
    return rows


def due_work_fn(ctx: Ctx, inp: DueWorkIn) -> dict:
    """The lots on hand that expire within thirty days of the date or have expired."""
    as_of = inp.date or ctx.today
    horizon = as_of + timedelta(days=WINDOW_DAYS)
    due = [r for r in _held_lots(ctx)
           if r["lot"]["expiry_date"] is not None and r["lot"]["expiry_date"] <= horizon]
    if not due:
        return {"count": 0, "summary": "No lots expire within 30 days."}
    names = {r["id"]: r["name"] for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()}
    entries = []
    for r in due:
        day = r["lot"]["expiry_date"].strftime("%d %b %Y")
        when = f"expired on {day}" if r["lot"]["expiry_date"] < as_of else f"on {day}"
        entries.append(f"{r['lot']['number']} of {names[r['lot']['item_id']]}, {fmt_qty(r['qty'])} in "
                       f"{r['warehouse']['name']}, {when}")
    expired = sum(1 for r in due if r["lot"]["expiry_date"] < as_of)
    coming = len(due) - expired
    if expired and coming:
        head = (f"{expired} {'lot has' if expired == 1 else 'lots have'} expired and {coming} "
                f"{'lot expires' if coming == 1 else 'lots expire'} within 30 days")
    elif expired:
        head = f"{expired} {'lot has' if expired == 1 else 'lots have'} expired"
    else:
        head = f"{coming} {'lot expires' if coming == 1 else 'lots expire'} within 30 days"
    return {"count": len(due), "summary": f"{head}: " + "; ".join(entries) + "."}


DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)

SERVICES = [DUE_WORK]

DECLARES = {"due_work": [DueWork(service="due_work", batches=[])]}
