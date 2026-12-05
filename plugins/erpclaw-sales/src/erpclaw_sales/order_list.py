"""The sales order list, and the back-ordered lines of the daily run.

`list_sales_orders` reads each order with its status, totals and delivery
date, and each live line with what was ordered, delivered, invoiced and is
still due. The `back_ordered` filter keeps only orders past their delivery
date with goods still due, and returns each with all its lines.
`back_ordered_lines` is the daily run's read of those lines: it carries no
batch, so the run shows the line and prepares no card.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Amount, Contract, Input, Result, Service, ServiceModel, Shown
from erpclaw_core.masters import find_customer
from erpclaw_core.money import fmt_qty, quantize, to_decimal

from . import stock_sales as ss
from . import tables as t

@dataclass(frozen=True)
class ToolPlace:
    """Where the read sits in the tool index: its area and its place in it."""

    area: str
    place: int


@dataclass(frozen=True)
class DueWork:
    """A read the daily run shows: its service, and the batches it offers (none: a read only)."""

    service: str
    batches: list = field(default_factory=list)


class ListSalesOrders(Input):
    customer: str | None = Field(default=None, max_length=200, description="Customer name, if the owner named one.")
    status: Literal["open", "submitted", "partly_delivered", "delivered", "completed", "cancelled",
                    "all"] = Field(default="open", description="open = submitted, partly delivered and delivered.")
    back_ordered: bool = Field(default=False, description="Only orders past their delivery date with goods still due.")


STATUS_SETS = {"open": ("submitted", "partly_delivered", "delivered"), "submitted": ("submitted",),
               "partly_delivered": ("partly_delivered",), "delivered": ("delivered",),
               "completed": ("completed",), "cancelled": ("cancelled",),
               "all": ("submitted", "partly_delivered", "delivered", "completed", "cancelled")}

LABELS = {"open": "Open sales orders", "submitted": "Submitted sales orders",
          "partly_delivered": "Partly delivered sales orders", "delivered": "Delivered sales orders",
          "completed": "Completed sales orders", "cancelled": "Cancelled sales orders",
          "all": "All sales orders"}

LIMIT = 50
MORE = " (first 50 shown; ask for one customer to narrow it)"

FINAL = ("cancelled", "completed")


def _money_text(value, currency: str) -> str:
    """Money at the currency's scale, or zero when the order carries none."""
    if value is None:
        return format(quantize(Decimal(0), currency), "f")
    return format(quantize(to_decimal(value), currency), "f")


def _lines(ctx: Ctx, order: dict) -> tuple[list[dict], Decimal]:
    """The live lines' figures: ordered, delivered and invoiced quantities, what is still due, and what was
    delivered before the move (the one delivered rule counts it in delivered)."""
    state = ss.order_state(ctx, order)
    items = ss.items_by_id(ctx, {ln["item_id"] for ln in state.lines})
    rows, net = [], Decimal("0")
    for ln in state.lines:
        ordered = to_decimal(ln["quantity"])
        delivered = state.delivered[ln["id"]]
        invoiced = state.invoiced[ln["id"]]
        pre = state.pre_move[ln["id"]]
        due = ordered - delivered
        net += to_decimal(ln["amount"])
        rows.append({"line": ln["line_no"], "item": items[ln["item_id"]]["name"],
                     "ordered": fmt_qty(ordered), "delivered": fmt_qty(delivered),
                     "invoiced": fmt_qty(invoiced), "due": fmt_qty(due if due > 0 else Decimal(0)),
                     "pre_move": fmt_qty(pre), "due_qty": due if due > 0 else Decimal(0)})
    return rows, net


def _past_due(order: dict, rows: list[dict], today: dt.date) -> bool:
    """Past its delivery date with goods still due, and neither cancelled nor completed."""
    return (order["status"] not in FINAL and order["delivery_date"] < today
            and any(r["due_qty"] > 0 for r in rows))


def list_sales_orders(ctx: Ctx, inp: ListSalesOrders) -> Result:
    q = select(t.order, m.party.c.name.label("customer")).join(
        m.party, m.party.c.id == t.order.c.customer_id).where(
        t.order.c.company_id == ctx.company_id, t.order.c.status.in_(STATUS_SETS[inp.status])).order_by(
        t.order.c.posting_date, t.order.c.number)
    who, customer_name = "", None
    if inp.customer is not None:
        cust = find_customer(ctx, inp.customer)
        q = q.where(t.order.c.customer_id == cust["id"])
        customer_name = cust["name"]
        who = f" for {cust['name']}"
    found = []
    for r in ctx.conn.execute(q).mappings().all():
        order = dict(r)
        rows, net = _lines(ctx, order)
        found.append((order, r["customer"], rows, net))
    if inp.back_ordered:
        found = [e for e in found if _past_due(e[0], e[2], ctx.today)]
    label = LABELS[inp.status]
    if not found:
        return Result(f"{label}{who}: none.", {"count": 0, "customer_name": customer_name, "rows": []})
    shown = found[:LIMIT]
    more = MORE if len(found) > LIMIT else ""
    sh = Shown(ctx.currency)
    lines = [f"{label}{who}: {len(shown)}{more}."]
    data = []
    for order, customer, rows, net in shown:
        total = _money_text(order["total"], ctx.currency)
        lines.append(f"  {order['number']}  {order['posting_date']:%d %b %Y}  {customer}  {order['status']}  "
                     f"revision {int(order.get('revision') or 1)}  "
                     f"delivery {order['delivery_date']:%d %b %Y}  "
                     f"{sh.amount(to_decimal(order['total']), 'total', order['number'])}")
        for row in rows:
            of = f"{order['number']} line {row['line']}"
            sh.amounts += [Amount("ordered", of, row["ordered"], ctx.currency, kind="quantity"),
                           Amount("delivered", of, row["delivered"], ctx.currency, kind="quantity"),
                           Amount("invoiced", of, row["invoiced"], ctx.currency, kind="quantity"),
                           Amount("due", of, row["due"], ctx.currency, kind="quantity")]
            lines.append(f"    line {row['line']} {row['item']}: ordered {row['ordered']}, "
                         f"delivered {row['delivered']}, invoiced {row['invoiced']}, due {row['due']}")
        data.append({"number": order["number"], "customer": customer, "status": order["status"],
                     "revision": int(order.get("revision") or 1),
                     "delivery_date": order["delivery_date"].isoformat(), "total": total,
                     "net": _money_text(net, ctx.currency),
                     "discount": _money_text(order.get("discount_amount"), ctx.currency),
                     "import_ref": order.get("import_ref"),
                     "lines": [{k: row[k] for k in ("line", "item", "ordered", "delivered", "invoiced", "due",
                                                   "pre_move")} for row in rows]})
    return Result("\n".join(lines), {"count": len(shown), "customer_name": customer_name, "rows": data}, [],
                  sh.amounts)


LIST_CONTRACT = Contract(
    "list_sales_orders", "sales", "read",
    "List sales orders with their status, totals and delivery dates, and per line what is delivered, invoiced "
    "and still due.",
    ListSalesOrders, run=list_sales_orders, amounts=("total", "ordered", "delivered", "invoiced", "due"))

CONTRACTS = [LIST_CONTRACT]


# ---------------------------------------------------------------- the daily run's back-ordered lines
class BackOrderedLinesIn(ServiceModel):
    date: dt.date | None = None


class BackOrderedLine(ServiceModel):
    order: str
    line: int
    item: str
    due: str
    delivery_date: dt.date


class BackOrderedLinesOut(ServiceModel):
    count: int
    lines: list[BackOrderedLine]
    summary: str


def back_ordered_lines_fn(ctx: Ctx, inp: BackOrderedLinesIn) -> dict:
    """The live lines of orders past their delivery date with goods still due, oldest first."""
    as_of = inp.date or ctx.today
    q = select(t.order).where(t.order.c.company_id == ctx.company_id, ~t.order.c.status.in_(FINAL),
                               t.order.c.delivery_date < as_of).order_by(t.order.c.delivery_date,
                                                                         t.order.c.number)
    lines = []
    for r in ctx.conn.execute(q).mappings().all():
        order = dict(r)
        for row in _lines(ctx, order)[0]:
            if row["due_qty"] > 0:
                lines.append({"order": order["number"], "line": row["line"], "item": row["item"],
                              "due": row["due"], "delivery_date": order["delivery_date"]})
    if not lines:
        return {"count": 0, "lines": [], "summary": ""}
    oldest = min(ln["delivery_date"] for ln in lines)
    words = f"{oldest:%d %b %Y}"
    if len(lines) == 1:
        summary = f"1 sales order line is past its delivery date with goods still due; it was due on {words}."
    else:
        summary = (f"{len(lines)} sales order lines are past their delivery date with goods still due; the "
                   f"oldest was due on {words}.")
    return {"count": len(lines), "lines": lines, "summary": summary}


BACK_ORDERED_LINES = Service("back_ordered_lines", "read", BackOrderedLinesIn, BackOrderedLinesOut,
                             back_ordered_lines_fn)

SERVICES = [BACK_ORDERED_LINES]

DECLARES = {"tool_areas": {"list_sales_orders": ToolPlace(area="quotes_orders", place=100)},
            "due_work": [DueWork(service="back_ordered_lines", batches=[])]}
