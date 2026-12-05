"""An open sales order brought from the old system, for the move-in plugin only.

Two services: `preview_import_sales_order` (a read: every check the write
runs, writing nothing) and `import_sales_order` (a write, inside the commit
of an approved move-in card). One input: the customer and each item by id,
each line's quantity and the quantity the old system delivered before the
move, the delivery date, and the old system's order number.

The order is made as `create_sales_order` makes one: each line at the
customer's list rate when its list prices the item, else at the item's
rate, with the customer's shipping address; no discount. It keeps the old
number and each line's pre-move quantity. That quantity moves no stock and
posts nothing: the one delivered rule counts it, so the order starts part
delivered or delivered, and an order invoice later bills it at the order's
rate with no cost.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.items import item_allows
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.previews import CardRow, PreviewBase

from . import addresses as ad
from . import price_lists
from . import service as s
from . import stock_sales as ss
from . import tables as t
from .invoices import _period

CALLER = "move_in"


class ImportLineIn(ServiceModel):
    item_id: str
    quantity: Decimal
    delivered_before_move: Decimal = Decimal(0)


class ImportSalesOrderIn(ServiceModel):
    customer_id: str
    lines: list[ImportLineIn] = Field(min_length=1, max_length=20)
    delivery_date: dt.date
    import_ref: str = Field(min_length=1, max_length=60)

    @field_validator("import_ref", mode="before")
    @classmethod
    def _strip_ref(cls, value):
        return value.strip() if isinstance(value, str) else value


class ImportedLineOut(ServiceModel):
    line: int
    item_id: str
    item: str
    quantity: str
    delivered_before_move: str
    rate: str  # exact decimal text
    amount: str  # exact decimal text
    price_list: str | None = None  # the list that priced the line, else none


class ImportSalesOrderOut(PreviewBase):
    order_id: str | None  # none in the preview
    number: str | None  # none in the preview
    customer: str
    import_ref: str
    delivery_date: dt.date
    total: str  # exact decimal text
    items: list[ImportedLineOut]


@dataclass
class _Plan:
    customer: dict
    priced: list
    pre_move: list[Decimal]
    total: Decimal
    ship: dict | None


def _authorize(ctx: Ctx) -> None:
    """Only an approved move-in card's commit imports an order."""
    if card_plugin(ctx) != CALLER:
        raise Refusal("An open order is imported only inside the commit of an approved move-in card.",
                      "not_approved")


def _customer(ctx: Ctx, customer_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id,
        m.party.c.kind == "customer")).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such customer.", "customer_unknown")
    return dict(row)


def _item(ctx: Ctx, n: int, item_id: str) -> dict:
    row = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such item.", "item_unknown")
    item = dict(row)
    item_allows(ctx, item, "sell", field=f"lines.{n}.item_id")
    return item


def _refuse_used_ref(ctx: Ctx, ref: str) -> None:
    taken = ctx.conn.execute(select(t.order.c.number).where(
        t.order.c.company_id == ctx.company_id, t.order.c.import_ref == ref)).scalar_one_or_none()
    if taken is not None:
        raise Refusal(f"Open order {ref} is already imported as {taken}.", "import_ref_used")


def _plan(ctx: Ctx, inp: ImportSalesOrderIn) -> _Plan:
    """Everything both services need: the customer, each line priced as a new order prices it, each line's
    pre-move quantity checked against its quantity, and the old number not used before."""
    customer = _customer(ctx, inp.customer_id)
    lines, before = [], []
    for n, line in enumerate(inp.lines):
        item = _item(ctx, n, line.item_id)
        qty = to_decimal(line.quantity)
        pre = to_decimal(line.delivered_before_move)
        if pre < 0:
            raise Refusal(f"The quantity of {item['name']} delivered before the move can't be below zero.",
                          "bad_quantity", field=f"lines.{n}.delivered_before_move")
        if pre > qty:
            raise Refusal(f"{fmt_qty(pre)} {item['name']} delivered before the move is more than the "
                          f"{fmt_qty(qty)} ordered.", "pre_move_exceeds_order",
                          field=f"lines.{n}.delivered_before_move")
        lines.append((item, qty))
        before.append(pre)
    ss.guard(ctx, [item for item, _ in lines])
    priced, net = s.price_lines(ctx, lines, customer_id=customer["id"])
    _refuse_used_ref(ctx, inp.import_ref)
    return _Plan(customer, priced, before, net, ad.shipping_row(ctx, customer["id"]))


def _read_set(ctx: Ctx, plan: _Plan) -> list[list[str]]:
    """The rows the caller's card binds: the company, today's period, the customer, each item, the price rows
    that priced the lines, and the shipping address the order keeps."""
    rows = [("company", ctx.company_id), _period(ctx, ctx.today), ("party", plan.customer["id"]),
            *[("item", p.item["id"]) for p in plan.priced]]
    if plan.ship is not None:
        rows.append(("sales_customer_address", plan.ship["id"]))
    rows += price_lists.price_read_rows(ctx, plan.customer["id"], [p.item["id"] for p in plan.priced])
    seen, out = set(), []
    for row in rows:
        if row not in seen:
            seen.add(row)
            out.append([row[0], row[1]])
    return out


def _output(ctx: Ctx, inp: ImportSalesOrderIn, plan: _Plan, made: dict | None) -> dict:
    """The answer of both services: the order's lines priced, its total, the rows to bind and the card's rows.
    Nothing posts, so there are no posting lines."""
    total = format(plan.total, "f")
    items = [{"line": n, "item_id": p.item["id"], "item": p.item["name"], "quantity": fmt_qty(p.quantity),
              "delivered_before_move": fmt_qty(pre), "rate": format(p.rate, "f"), "amount": format(p.amount, "f"),
              "price_list": p.price_list}
             for n, (p, pre) in enumerate(zip(plan.priced, plan.pre_move), 1)]
    card_rows = [CardRow(label="Customer", value=plan.customer["name"]).model_dump(),
                 CardRow(label="Old number", value=inp.import_ref).model_dump(),
                 CardRow(label="Delivery date", value=inp.delivery_date.isoformat()).model_dump(),
                 CardRow(label="Total", value=f"{total} {ctx.currency}").model_dump()]
    return {"order_id": made["id"] if made else None, "number": made["number"] if made else None,
            "customer": plan.customer["name"], "import_ref": inp.import_ref,
            "delivery_date": inp.delivery_date.isoformat(), "total": total, "items": items, "lines": [],
            "read_set": _read_set(ctx, plan), "card_rows": card_rows}


def preview_import_sales_order(ctx: Ctx, inp: ImportSalesOrderIn) -> dict:
    """Every check the write runs, writing nothing: the priced lines, the total and the rows to bind."""
    return _output(ctx, inp, _plan(ctx, inp), None)


def import_sales_order(ctx: Ctx, inp: ImportSalesOrderIn) -> dict:
    """Make the order inside an approved move-in card's commit: plan it again under the chain lock, so the old
    number is checked under the lock every import takes, then write it through the new-order path with its old
    number and each line's pre-move quantity."""
    _authorize(ctx)
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp)
    made = ss.create_order(ctx, plan.customer, plan.priced, plan.total, inp.delivery_date, None,
                           ship_to_address_id=plan.ship["id"] if plan.ship is not None else None,
                           import_ref=inp.import_ref, pre_move=plan.pre_move)
    return _output(ctx, inp, plan, made)


PREVIEW_IMPORT_SALES_ORDER = Service("preview_import_sales_order", "read", ImportSalesOrderIn,
                                     ImportSalesOrderOut, preview_import_sales_order)
IMPORT_SALES_ORDER = Service("import_sales_order", "write", ImportSalesOrderIn, ImportSalesOrderOut,
                             import_sales_order)

SERVICES = [PREVIEW_IMPORT_SALES_ORDER, IMPORT_SALES_ORDER]

DECLARES: dict = {}
