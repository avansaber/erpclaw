"""Cancel a sales order that has nothing delivered.

The order stays in the list, marked cancelled: its status becomes
`cancelled` with the day the cancel was approved, and nothing posts to the
books. A cancel is refused for an unknown order, for an order that is
already cancelled, and for an order with any delivery, naming its first
delivery: an invoice of an order always bills a delivery, and it is never a
draft, so the delivery check also covers an order with any invoice. A
cancelled order is never delivered or invoiced again.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import customer_label
from erpclaw_core.money import to_decimal
from erpclaw_core.outcomes import committed_result

from . import stock_sales as ss
from . import tables as t

NAME = "cancel_sales_order"
BOOK_LINE = "Nothing posts to the books: the order stays in the list, marked cancelled."


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _money(sh: Shown, v, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


class CancelSalesOrder(Input):
    order: str = Field(
        description="The sales order's number as the owner named it, e.g. SO-2026-00002.", max_length=30)


@dataclass
class CancelPlan:
    order: dict
    customer: dict


def _customer(ctx: Ctx, order: dict) -> dict:
    return dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == order["customer_id"])).mappings().one())


def _resolve_cancel(ctx: Ctx, order: dict) -> CancelPlan:
    """The order to cancel, with its customer. An already cancelled order and an order with any delivery are
    refused, in that order; the delivery refusal names the order's first delivery."""
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is already cancelled.", "already_cancelled")
    first = ss.first_delivery(ctx, order["id"])
    if first is not None:
        raise Refusal(f"{order['number']} has delivery {first['number']}, so it can't be cancelled.",
                      "order_delivered")
    return CancelPlan(order, _customer(ctx, order))


def preview_cancel_order(ctx: Ctx, inp: CancelSalesOrder) -> Preview:
    plan = _resolve_cancel(ctx, ss.find_order(ctx, inp.order))
    order, sh = plan.order, Shown(ctx.currency)
    total = to_decimal(order["total"])
    sh.line("Order", order["number"])
    sh.line("Customer", customer_label(ctx, plan.customer))
    sh.line("Total", _money(sh, total))
    sh.line("Delivery date", f"{order['delivery_date']:%d %b %Y}")
    sh.book(BOOK_LINE)
    sh.title("Cancel a sales order")
    return Preview(sh.card(), _token(order["id"], order["status"], order["revision"], order["total"],
                                     order["delivery_date"], plan.customer["id"]),
                   needs=ApprovalNeeds(amount=total))


def read_set_cancel_order(ctx: Ctx, inp: CancelSalesOrder) -> list[tuple[str, str]]:
    plan = _resolve_cancel(ctx, ss.find_order(ctx, inp.order))
    return [("company", ctx.company_id), ("party", plan.customer["id"]), ("sales_order", plan.order["id"])]


def _cancelled_result(ctx: Ctx, order: dict, customer: dict) -> Result:
    """A cancel's result from the stored order row."""
    sh = Shown(ctx.currency)
    shown = _money(sh, to_decimal(order["total"]), "total", order["number"])
    return Result(f"Cancelled sales order {order['number']} for {customer_label(ctx, customer)} ({shown}).",
                  {"number": order["number"], "status": order["status"]}, [shown], sh.amounts)


def commit_cancel_order(ctx: Ctx, inp: CancelSalesOrder, key: str) -> Result:
    """The cancel under the order's lock, its guards read again there: only a submitted order moves."""
    plan = _resolve_cancel(ctx, ss.lock_order(ctx, ss.find_order(ctx, inp.order)["id"]))
    order = plan.order
    moved = ctx.conn.execute(t.order.update().where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == order["id"], t.order.c.status == "submitted"
    ).values(status="cancelled", cancelled_at=ctx.today))
    if moved.rowcount != 1:
        raise Refusal("That order changed while it was being cancelled; nothing was saved.", "conflict")
    audit(ctx, NAME, "sales_order", order["id"], detail={"number": order["number"], "status": "cancelled"})
    done = dict(ctx.conn.execute(select(t.order).where(t.order.c.id == order["id"])).mappings().one())
    return _cancelled_result(ctx, done, plan.customer)


def cancel_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed cancel by its operation key, from its stored outcome: the order row's key is its create
    card's."""
    return committed_result(ctx, key, contract=NAME)


CANCEL_SALES_ORDER = WriteContract(
    NAME, "sales", "write",
    "Cancel a sales order that has nothing delivered.",
    CancelSalesOrder, preview=preview_cancel_order, commit=commit_cancel_order,
    find_by_operation_key=cancel_by_key, read_set=read_set_cancel_order, amounts=("total",),
    moves_money=False)

CONTRACTS = [CANCEL_SALES_ORDER]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="quotes_orders", place=120)},
            "approval_amounts": [NAME], "rights": {NAME: "reverse"}}
