"""Past outflow of stock, for the reorder demand: the `out` quantities of one item's live entries since a date.

The one read other plugins use to learn what moved out: every live `out` entry of the item in every
warehouse on or after the date counts, whatever took it (a sale, a write-off, a count loss); a return
is an `in` entry, so it never subtracts. Liveness comes from the service's own `live_entries`: a
reversed issue and its mirror both fall out, and no second ledger rule is kept here.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import service as s
from . import tables as t

NAME = "stock_outflow"

ZERO = Decimal(0)


class StockOutflowIn(ServiceModel):
    item: str
    since: dt.date


class StockOutflowOut(ServiceModel):
    item: str
    since: dt.date
    out_qty: str


def outflow(ctx: Ctx, item_id: str, since: dt.date) -> Decimal:
    """The item's outflow since the date: its live `out` quantities in every warehouse, as one figure."""
    s.stock_item(ctx, item_id)
    rows = [dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == item_id,
        t.entry.c.direction == "out", t.entry.c.posting_date >= since)).mappings()]
    return sum((r["qty"] for r in s.live_entries(rows)), ZERO)


def stock_outflow_fn(ctx: Ctx, inp: StockOutflowIn) -> dict:
    """Past outflow for the calling plugin: the item's live `out` quantities since the date, as text."""
    return {"item": inp.item, "since": inp.since.isoformat(),
            "out_qty": s.qty_text(outflow(ctx, inp.item, inp.since))}


STOCK_OUTFLOW = Service(NAME, "read", StockOutflowIn, StockOutflowOut, stock_outflow_fn)

SERVICES = [STOCK_OUTFLOW]
