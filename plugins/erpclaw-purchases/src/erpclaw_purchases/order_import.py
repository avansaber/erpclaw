"""An open purchase order brought from the old system, for the move-in plugin only.

Two services: `preview_import_purchase_order` (a read: every check the write
runs, writing nothing) and `import_purchase_order` (a write, inside the
commit of an approved move-in card). One input: the supplier and each item
by id, each line's quantity and the old order's rate, a service line's
expense account, what the old system received and billed before the move,
the delivery date, and the old system's order number.

The order is made as `create_purchase_order` makes one, through its checks,
its plan and its insert: today's date, each line expected on the delivery
date, each stock line in the warehouse its item receives into, no discount,
no tax and no tags. It keeps the old number. Only an order the old system
has neither received nor billed any of comes in: the order line holds no
received or billed figure from before the move, so goods received or billed
there would be received or billed again here.

An open bill from the old system comes in on its own, with no link to an
order; when the supplier has such bills the preview names them, so the
owner can leave out an order one of them already bills.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import fmt_qty, quantize, to_decimal
from erpclaw_core.previews import CardRow, PreviewBase

from . import order_tables as ot
from . import orders as po
from . import tables as t

CALLER = "move_in"
BY_HAND = "Only an order with nothing received or billed yet comes in here; enter this order by hand."


class ImportLineIn(ServiceModel):
    item_id: str
    quantity: Decimal = Field(gt=0)
    rate: Decimal = Field(gt=0)
    account: str | None = None
    received_before_move: Decimal = Field(default=Decimal(0), ge=0)
    billed_before_move: Decimal = Field(default=Decimal(0), ge=0)


class ImportPurchaseOrderIn(ServiceModel):
    supplier_id: str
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
    rate: str  # exact decimal text
    amount: str  # exact decimal text
    account: str | None = None  # a service line's expense account, number and name
    warehouse: str | None = None  # a stock line's warehouse, else none


class ImportPurchaseOrderOut(PreviewBase):
    order_id: str | None  # none in the preview
    number: str | None  # none in the preview
    supplier: str
    import_ref: str
    delivery_date: dt.date
    total: str  # exact decimal text
    items: list[ImportedLineOut]
    warnings: list[str] = []


@dataclass
class _Plan:
    order: po.OrderPlan
    opening_bills: list[dict]


def _authorize(ctx: Ctx) -> None:
    """Only an approved move-in card's commit imports an order."""
    if card_plugin(ctx) != CALLER:
        raise Refusal("An open order is imported only inside the commit of an approved move-in card.",
                      "not_approved")


def _nothing_before_the_move(n: int, line: ImportLineIn, item: dict) -> None:
    """Refuse a line the old system received or billed any of: the order would receive or bill it again."""
    received = to_decimal(line.received_before_move)
    if received > 0:
        raise Refusal(f"{fmt_qty(received)} {item['name']} arrived before the move. {BY_HAND}",
                      "received_before_move", field=f"lines.{n}.received_before_move")
    billed = to_decimal(line.billed_before_move)
    if billed > 0:
        raise Refusal(f"{fmt_qty(billed)} {item['name']} were billed before the move. {BY_HAND}",
                      "billed_before_move", field=f"lines.{n}.billed_before_move")


def _refuse_used_ref(ctx: Ctx, ref: str) -> None:
    taken = ctx.conn.execute(select(ot.purchase_order.c.number).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.import_ref == ref)).scalar_one_or_none()
    if taken is not None:
        raise Refusal(f"Open order {ref} is already imported as {taken}.", "import_ref_used")


def _opening_bills(ctx: Ctx, supplier_id: str) -> list[dict]:
    """The supplier's bills brought in at the move and not cancelled, in bill number order."""
    pb = t.purchase_bill
    return [dict(r) for r in ctx.conn.execute(select(
        pb.c.id, pb.c.number, pb.c.old_number, pb.c.total, pb.c.currency).where(
        pb.c.company_id == ctx.company_id, pb.c.supplier_id == supplier_id, pb.c.opening.is_(True),
        pb.c.status != "cancelled").order_by(pb.c.number)).mappings()]


def _plan(ctx: Ctx, inp: ImportPurchaseOrderIn) -> _Plan:
    """The order checks of a new order, each line refused when the old system received or billed any of it,
    then the order planned as a new order is, and the old number not used before."""
    supplier = po.supplier_by_id(ctx, inp.supplier_id)
    checked = po.check_order(ctx, supplier, inp.lines, lambda n, line: po.item_by_id(ctx, line.item_id),
                             item_key="item_id", line_check=_nothing_before_the_move)
    request = po.OrderRequest(supplier["id"], inp.delivery_date, tuple(
        po.ResolvedLine(found.item["id"], to_decimal(line.quantity), to_decimal(line.rate),
                        account_id=found.account["id"] if found.account is not None else None,
                        expected_date=inp.delivery_date, warehouse_id=found.warehouse_id,
                        warehouse_name=found.warehouse_name, warn_no_warehouse=found.warn_no_warehouse)
        for line, found in zip(inp.lines, checked)))
    order = po.plan_order(ctx, request)
    _refuse_used_ref(ctx, inp.import_ref)
    return _Plan(order, _opening_bills(ctx, supplier["id"]))


def _bills_warning(plan: _Plan) -> list[str]:
    """One warning naming the supplier's bills from the move, when it has any."""
    if not plan.opening_bills:
        return []
    named = ", ".join(
        f"{bill['old_number'] or bill['number']} "
        f"({format(quantize(to_decimal(bill['total']), bill['currency']), 'f')} {bill['currency']})"
        for bill in plan.opening_bills)
    return [f"{plan.order.supplier['name']} has bills from the move: {named}. If one of them already bills "
            "part of this order, leave this order out: it would be billed again."]


def _read_set(ctx: Ctx, plan: _Plan) -> list[list[str]]:
    """The rows the caller's card binds: the order plan's rows and each bill from the move the card names."""
    rows = [*plan.order.read_set, *[("purchase_bill", bill["id"]) for bill in plan.opening_bills]]
    seen, out = set(), []
    for row in rows:
        if row not in seen:
            seen.add(row)
            out.append([row[0], row[1]])
    return out


def _output(ctx: Ctx, inp: ImportPurchaseOrderIn, plan: _Plan, made: dict | None) -> dict:
    """The answer of both services: the order's lines, its total, the warnings, the rows to bind and the card's
    rows. Nothing posts, so there are no posting lines."""
    order = plan.order
    total = format(order.total, "f")
    items = [{"line": n, "item_id": line.item["id"], "item": line.item["name"], "quantity": fmt_qty(line.quantity),
              "rate": format(line.rate, "f"), "amount": format(line.amount, "f"),
              "account": (f"{line.account['number']} {line.account['name']}"
                          if line.account is not None else None),
              "warehouse": line.warehouse_name}
             for n, line in enumerate(order.lines, 1)]
    card_rows = [CardRow(label="Supplier", value=order.supplier["name"]).model_dump(),
                 CardRow(label="Old number", value=inp.import_ref).model_dump(),
                 CardRow(label="Delivery date", value=inp.delivery_date.isoformat()).model_dump(),
                 CardRow(label="Total", value=f"{total} {ctx.currency}").model_dump()]
    return {"order_id": made["id"] if made else None, "number": made["number"] if made else None,
            "supplier": order.supplier["name"], "import_ref": inp.import_ref,
            "delivery_date": inp.delivery_date.isoformat(), "total": total, "items": items,
            "warnings": po.warehouse_warnings(order) + _bills_warning(plan), "lines": [],
            "read_set": _read_set(ctx, plan), "card_rows": card_rows}


def preview_import_purchase_order(ctx: Ctx, inp: ImportPurchaseOrderIn) -> dict:
    """Every check the write runs, writing nothing: the order's lines, the total, the warnings and the rows to
    bind."""
    return _output(ctx, inp, _plan(ctx, inp), None)


def import_purchase_order(ctx: Ctx, inp: ImportPurchaseOrderIn) -> dict:
    """Make the order inside an approved move-in card's commit: plan it again under the chain lock, so the old
    number is checked under the lock every import takes, then write it through the new-order insert with its
    old number."""
    _authorize(ctx)
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp)
    made = po.insert_order(ctx, plan.order, None, import_ref=inp.import_ref)
    return _output(ctx, inp, plan, made)


PREVIEW_IMPORT_PURCHASE_ORDER = Service("preview_import_purchase_order", "read", ImportPurchaseOrderIn,
                                        ImportPurchaseOrderOut, preview_import_purchase_order)
IMPORT_PURCHASE_ORDER = Service("import_purchase_order", "write", ImportPurchaseOrderIn, ImportPurchaseOrderOut,
                                import_purchase_order)

SERVICES = [PREVIEW_IMPORT_PURCHASE_ORDER, IMPORT_PURCHASE_ORDER]

DECLARES: dict = {}
