"""The lines of a sales order still to deliver, for pick lists.

One read service, `undelivered_lines`: given an order id, it answers the
order's number and status with each live line's ordered, delivered and
still undelivered quantities. Delivered comes from the one delivered
rule, `stock_sales.order_state`, so later changes to that rule flow
through with no change here. A cancelled order answers its lines with
nothing undelivered.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import fmt_qty, to_decimal

from . import stock_sales as ss
from . import tables as t


class UndeliveredLinesIn(ServiceModel):
    order: str


class UndeliveredLine(ServiceModel):
    line_id: str
    line: int
    item_id: str
    item: str
    ordered: str
    delivered: str
    undelivered: str


class UndeliveredLinesOut(ServiceModel):
    number: str
    status: str
    lines: list[UndeliveredLine]


def undelivered_lines(ctx: Ctx, inp: UndeliveredLinesIn) -> dict:
    """Each live line's ordered, delivered and undelivered quantities.

    The order by its id; an unknown id is refused. Undelivered is ordered
    less delivered, never below zero; a cancelled order carries none.
    """
    row = ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == inp.order)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find a sales order with id '{inp.order}'.", "order_unknown")
    order = dict(row)
    state = ss.order_state(ctx, order)
    items = ss.items_by_id(ctx, {ln["item_id"] for ln in state.lines})
    lines = []
    for ln in state.lines:
        ordered = to_decimal(ln["quantity"])
        delivered = state.delivered[ln["id"]]
        left = ordered - delivered
        if left < 0 or order["status"] == "cancelled":
            left = to_decimal(0)
        lines.append({"line_id": ln["id"], "line": ln["line_no"], "item_id": ln["item_id"],
                      "item": items[ln["item_id"]]["name"], "ordered": fmt_qty(ordered),
                      "delivered": fmt_qty(delivered), "undelivered": fmt_qty(left)})
    return {"number": order["number"], "status": order["status"], "lines": lines}


SERVICE = Service("undelivered_lines", "read", UndeliveredLinesIn, UndeliveredLinesOut, undelivered_lines)

SERVICES = [SERVICE]

DECLARES: dict = {}
