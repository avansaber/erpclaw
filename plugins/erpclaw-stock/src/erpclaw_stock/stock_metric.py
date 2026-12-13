"""The stock_on_hand figure: how many of an item are in stock, and what they are worth.

For an item (required) and an optional warehouse: the quantity on hand and its
value at the item's cost method (fifo or moving_average), as of today or a sent
date, summed from the stock ledger (entries dated on or before the as-of date).

GetMetric passes its item and warehouse fields to this figure: send
{"metric": "stock_on_hand", "item": "<item>", "warehouse": "<warehouse>"}.
The warehouse is optional; without it every warehouse is counted.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.money import fmt_qty, quantize
from erpclaw_core.periods import Period

from . import service as s
from . import tables as t

ZERO = Decimal(0)


def _stock_item_names(ctx: Ctx) -> list[str]:
    """Every stock-kind item's name, for the missing-item choices."""
    return sorted(ctx.conn.execute(select(m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.kind == "stock")
        .order_by(m.item.c.name)).scalars().all())


def _sums(ctx: Ctx, item_id: str, warehouse_id: str, as_of) -> tuple[Decimal, Decimal]:
    """Quantity and value on hand from the ledger.

    Ins add and outs subtract. A value entry (a landed cost's share, quantity 0)
    adds its value; its mirror, which names the entry it reverses, subtracts it.
    """
    rows = ctx.conn.execute(select(t.entry.c.direction, t.entry.c.qty, t.entry.c.value,
                                   t.entry.c.reverses_entry_id).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == item_id,
        t.entry.c.warehouse_id == warehouse_id, t.entry.c.posting_date <= as_of)).all()
    qty, value = ZERO, ZERO
    for direction, q, v, reverses in rows:
        sign = 1 if direction == "in" or (direction == "adj" and reverses is None) else -1
        qty += sign * q
        value += sign * v
    return qty, value


def run(ctx: Ctx, period: Period, item_name: str | None, warehouse_name: str | None) -> MetricResult:
    """One item's on-hand quantity and value, optionally in one warehouse.

    item_name is GetMetric.item (the item, required); warehouse_name is
    GetMetric.warehouse (the warehouse, optional). The as-of date is
    period.end, which get_metric caps at today for a balance.
    """
    if item_name is None or not str(item_name).strip():
        names = _stock_item_names(ctx)
        raise Refusal("Which item's stock on hand?", "item_missing", field="item",
                      options=names, choices=[{"label": n, "ref": n} for n in names])
    item = masters.find_item(ctx, item_name)
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is not kept in stock, so it has no stock on hand.",
                      "item_not_stock")
    method = s.stock_item(ctx, item["id"])["method"]
    warehouses = s.warehouses(ctx)
    if warehouse_name:
        chosen = masters._match(warehouses, warehouse_name, "warehouse")
        selected = [chosen]
    else:
        selected = list(warehouses)
    as_of = period.end
    per: list[tuple[dict, Decimal, Decimal]] = []
    for wh in selected:
        qty, value = _sums(ctx, item["id"], wh["id"], as_of)
        per.append((wh, qty, value))
    total_qty = sum((qty for _, qty, _ in per), ZERO)
    total_value = quantize(sum((value for _, _, value in per), ZERO), ctx.currency)
    day = as_of.strftime("%d %b %Y")
    basis = f"stock ledger entries for {item['name']} dated on or before {day}"
    how = f"{method}; {fmt_qty(total_qty)} {item['unit']} on hand"
    rows = [MetricRow(wh["name"], quantize(value, ctx.currency),
                      f"{fmt_qty(qty)} {item['unit']} on hand")
            for wh, qty, value in per]
    return MetricResult("stock_on_hand", "Stock on hand", period, basis, total_value,
                        rows=rows, row_count=len(per), method=how, as_of=True)


STOCK_ON_HAND = Metric("stock_on_hand", "Stock on hand",
                       "quantity and value of an item in stock, as of a date",
                       run, as_of=True, planned=None)
