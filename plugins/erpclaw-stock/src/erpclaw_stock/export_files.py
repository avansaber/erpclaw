"""Stock's export file: the on-hand stock as CSV rows.

The builder returns its header and its rows as plain dicts; figures cross as the database's exact spelling
(SQL casts, like the journal CSV). It reads the stock tables from this plugin's own tables.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import Text, cast, func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx

from . import tables as t

STOCK_HEADER = ("warehouse", "item", "quantity", "value")


def _stock(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    warehouse, entry, item = t.warehouse, t.entry, m.item
    # A pair's movements never go back in time, so its latest entry then is its
    # on-hand then; a pair with no movement by hi held nothing.
    latest = select(entry.c.warehouse_id, entry.c.item_id,
                    func.max(entry.c.seq).label("seq")).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_date <= hi).group_by(
        entry.c.warehouse_id, entry.c.item_id).subquery()
    rows = ctx.conn.execute(select(
        warehouse.c.name.label("warehouse"), item.c.name.label("item"),
        cast(entry.c.qty_after, Text).label("quantity"),
        cast(entry.c.value_after, Text).label("value")).select_from(entry.join(
            latest, (latest.c.warehouse_id == entry.c.warehouse_id) & (latest.c.item_id == entry.c.item_id)
            & (latest.c.seq == entry.c.seq)).join(
            warehouse, (warehouse.c.company_id == entry.c.company_id)
            & (warehouse.c.id == entry.c.warehouse_id)).join(
            item, (item.c.company_id == entry.c.company_id) & (item.c.id == entry.c.item_id))).where(
        entry.c.company_id == ctx.company_id
    ).order_by(warehouse.c.position, item.c.name)).mappings().all()
    return STOCK_HEADER, [dict(row) for row in rows]
