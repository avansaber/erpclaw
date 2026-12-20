"""Order from proposals: one card turns the reorder proposals into submitted purchase orders.

The rows are the reorder read's own proposals, grouped by warehouse and preferred supplier: one order for
each group, each planned and saved by the purchase order's own plan and commit, at the item's standard rate
for the suggested quantity. A proposal with no preferred supplier is shown and not ordered. An order posts
nothing: it is a promise, not a debt.
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from decimal import Decimal
import hashlib
import json
import uuid

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.items import item_allows
from erpclaw_core.money import fmt_qty, quantize, to_decimal
from erpclaw_core.outcomes import committed_result

from .orders import BOOK_LINE, OrderPlan, OrderRequest, ResolvedLine, commit_order, plan_order
from .reorder import reorder_proposals
from .suppliers import refuse_if_blocked

NAME = "order_from_proposals"
BY_HAND = "no supplier: order it by hand"


class OrderFromProposals(Input):
    delivery_date: dt.date = Field(description="When the suppliers should deliver (ISO).")
    items: list[str] | None = Field(default=None, max_length=50, description=(
        "The item names to order, each exactly as said; leave out to order every proposal."))
    warehouse: str | None = Field(default=None, max_length=140, description=(
        "Only this warehouse's proposals, as named; leave out for every warehouse."))


@dataclass
class ProposalOrder:
    warehouse: str
    plan: OrderPlan


@dataclass
class ProposalOrders:
    orders: list[ProposalOrder]
    by_hand: list[dict]
    total: Decimal
    read_set: list[tuple[str, str]]


def _chosen(ctx: Ctx, inp: OrderFromProposals) -> list[dict]:
    """The proposals the card is for: every one, or those of the named warehouse and items."""
    rows = reorder_proposals(ctx, as_of=ctx.today)
    if not rows:
        raise Refusal("No items sit at or under their reorder level, so there is nothing to order.",
                      "nothing_to_order")
    if inp.warehouse is not None:
        names = sorted({row["warehouse"] for row in rows})
        rows = [row for row in rows
                if masters.normalise_name(row["warehouse"]) == masters.normalise_name(inp.warehouse)]
        if not rows:
            raise Refusal(f"No proposal is for a warehouse called '{inp.warehouse}'. The proposals are for: "
                          f"{'; '.join(names)}.", "nothing_to_order", field="warehouse")
    if inp.items:
        wanted = set()
        for n, said in enumerate(inp.items):
            try:
                item = masters.find_item(ctx, said)
            except Refusal as exc:
                exc.data["field"] = f"items.{n}"
                raise
            if not any(row["item_id"] == item["id"] for row in rows):
                raise Refusal(f"{item['name']} has no reorder proposal, so there is nothing to order for it.",
                              "nothing_to_order", field=f"items.{n}")
            wanted.add(item["id"])
        rows = [row for row in rows if row["item_id"] in wanted]
    return rows


def plan_proposal_orders(ctx: Ctx, inp: OrderFromProposals) -> ProposalOrders:
    """One order request for each warehouse and preferred supplier, planned by the order's own plan."""
    rows = _chosen(ctx, inp)
    by_hand = [row for row in rows if row["supplier_id"] is None]
    if len(by_hand) == len(rows):
        raise Refusal(f"No proposal here has a preferred supplier, so there is nothing to order: order "
                      f"{', '.join(row['item'] for row in by_hand)} by hand.", "nothing_to_order")
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_(sorted({row["item_id"] for row in rows})))).mappings()}
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if row["supplier_id"] is not None:
            item_allows(ctx, items[row["item_id"]], "buy", field="items")
            groups.setdefault((row["warehouse_id"], row["supplier_id"]), []).append(row)
    orders, read = [], set()
    for group in sorted(groups.values(), key=lambda g: (g[0]["warehouse"], g[0]["supplier"])):
        request = OrderRequest(group[0]["supplier_id"], inp.delivery_date, tuple(
            ResolvedLine(row["item_id"], row["suggested"], to_decimal(items[row["item_id"]]["standard_rate"]),
                         expected_date=inp.delivery_date, filled_rate=True, filled_expected=True,
                         warehouse_id=row["warehouse_id"], warehouse_name=row["warehouse"])
            for row in group))
        plan = plan_order(ctx, request)
        refuse_if_blocked(plan.supplier, ctx.today, "no order can be made")
        orders.append(ProposalOrder(group[0]["warehouse"], plan))
        read.update(plan.read_set)
    for row in rows:
        read.update(tuple(entry) for entry in row["read_set"])
    total = quantize(sum((order.plan.total for order in orders), Decimal(0)), ctx.currency)
    return ProposalOrders(orders, by_hand, total, sorted(read))


def preview(ctx: Ctx, inp: OrderFromProposals) -> Preview:
    plan = plan_proposal_orders(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Create purchase orders from the reorder proposals")
    sh.line("Delivery date", f"{inp.delivery_date:%d %b %Y}")
    for order in plan.orders:
        sh.line("Supplier", order.plan.supplier["name"])
        sh.line("Warehouse", order.warehouse)
        for line in order.plan.lines:
            rate, amount = sh.unit_price(line.rate), sh.amount(line.amount)
            sh.line(line.item["name"], f"{fmt_qty(line.quantity)} x {rate} = {amount}")
        if order.plan.by_tax:
            sh.line("Untaxed", f"{sh.amount(order.plan.untaxed)} {ctx.currency}")
            for entry in order.plan.by_tax:
                sh.line("Tax", f"{entry['name']} on {sh.amount(entry['base'])} = {sh.amount(entry['amount'])}")
        sh.line("Total", f"{sh.amount(order.plan.total)} {ctx.currency}")
    for row in plan.by_hand:
        sh.line(row["item"], f"{sh.quantity(fmt_qty(row['suggested']))} {row['unit']} suggested in "
                             f"{row['warehouse']}; {BY_HAND}")
    if len(plan.orders) > 1:
        sh.line("All orders", f"{sh.amount(plan.total)} {ctx.currency}")
    sh.book(BOOK_LINE)
    sh.footer("Each rate is the item's standard rate; each line is expected on the delivery date.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()
                           ).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def read_set(ctx: Ctx, inp: OrderFromProposals) -> list[tuple[str, str]]:
    return plan_proposal_orders(ctx, inp).read_set


def commit(ctx: Ctx, inp: OrderFromProposals, key: str) -> Result:
    plan = plan_proposal_orders(ctx, inp)
    # Each order's own key: the card's key with the order's number on the card, as one id.
    saved = [commit_order(ctx, order.plan.request, str(uuid.uuid5(uuid.NAMESPACE_URL, f"{key}:{n}")))
             for n, order in enumerate(plan.orders, 1)]
    numbers = [out.data["number"] for out in saved]
    return Result("\n".join(out.text for out in saved), {"numbers": numbers, "count": len(numbers)},
                  [figure for out in saved for figure in out.figures],
                  [amount for out in saved for amount in out.amounts])


ORDER_FROM_PROPOSALS = WriteContract(
    NAME, "purchases", "write",
    "Turn the reorder proposals into submitted purchase orders: one for each warehouse and preferred supplier.",
    OrderFromProposals, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    moves_money=False, policy_class="ask", amounts=("total",), planned=None)

CONTRACTS = [ORDER_FROM_PROPOSALS]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="reorder", place=30)},
    "approval_amounts": [NAME],
}
