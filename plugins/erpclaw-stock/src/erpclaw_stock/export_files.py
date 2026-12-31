"""Stock's export file: the on-hand stock as CSV rows.

The builder returns its header and its rows as plain dicts; figures cross as exact decimal text (the quantity as
stock writes it, the value at the currency's places). It reads the stock tables from this plugin's own tables.
"""
from __future__ import annotations

from datetime import date

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.money import fmt_qty, quantize, to_decimal

from . import tables as t

STOCK_HEADER = ("warehouse", "item", "quantity", "value")


def _stock(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    """Each pair that moved by `hi`, with the quantity and value of its entries dated on or before `hi`, added up:
    ins add and outs take away, a value entry adds its value and its mirror or a cut takes it away. A movement may
    be dated before an entry already written (one before an undone receipt, opening stock again), so the running
    figures of a pair's last entry are not that day's."""
    warehouse, entry, item = t.warehouse, t.entry, m.item
    rows = ctx.conn.execute(select(
        warehouse.c.name.label("warehouse"), item.c.name.label("item"), entry.c.direction, entry.c.qty,
        entry.c.value, entry.c.reverses_entry_id).select_from(entry.join(
            warehouse, (warehouse.c.company_id == entry.c.company_id)
            & (warehouse.c.id == entry.c.warehouse_id)).join(
            item, (item.c.company_id == entry.c.company_id) & (item.c.id == entry.c.item_id))).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_date <= hi
    ).order_by(warehouse.c.position, item.c.name, entry.c.seq)).mappings().all()
    held: dict[tuple[str, str], list[Decimal]] = {}
    for row in rows:
        sign = 1 if row["direction"] == "in" or (row["direction"] == "adj" and row["reverses_entry_id"] is None) \
            else -1
        figures = held.setdefault((row["warehouse"], row["item"]), [Decimal(0), Decimal(0)])
        figures[0] += sign * to_decimal(row["qty"])
        figures[1] += sign * to_decimal(row["value"])
    return STOCK_HEADER, [{"warehouse": wh, "item": name, "quantity": fmt_qty(qty),
                           "value": format(quantize(value, ctx.currency), "f")}
                          for (wh, name), (qty, value) in held.items()]
