"""Open sales orders from the old system, one card for each order.

``import_movein_open_order`` brings one order the old system still had open: the customer and the
items by name, each item's quantity and what the old system delivered before the move, the delivery
date and the old order number. The sales plugin makes the order through its import services; this
module names nothing of the sales plugin but those services.

The quantity delivered before the move left the old system's stock: it moves no stock here and posts
nothing. The order counts it as delivered, and an invoice of the order later bills it.

Check order: the sign-off, the customer, the items, then the sales preview.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.item_contracts import no_float
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from .batches import refuse_if_signed_off

NAME = "import_movein_open_order"
PREVIEW_SERVICE = "sales.preview_import_sales_order"
IMPORT_SERVICE = "sales.import_sales_order"

Quantity = Annotated[Decimal, BeforeValidator(no_float), Field(gt=0, max_digits=18, decimal_places=4),
                     WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]
Delivered = Annotated[Decimal, BeforeValidator(no_float), Field(ge=0, max_digits=18, decimal_places=4),
                      WithJsonSchema({"type": "number", "minimum": 0})]


class OpenOrderItem(Input):
    item: str = Field(max_length=200, description="Item name exactly as the owner said it.")
    quantity: Quantity = Field(description="How many the customer ordered, exactly as the owner said.")
    delivered_before_move: Delivered | None = Field(
        default=None, description="How many the old system delivered already. Leave out when none.")


class ImportOpenOrder(Input):
    customer: str = Field(max_length=200, description="Customer name exactly as the owner said it.")
    items: list[OpenOrderItem] = Field(min_length=1, max_length=20)
    delivery_date: date = Field(description="When the customer wants it (ISO).")
    import_ref: str = Field(min_length=1, max_length=60,
                            description="The order's number in the old system, exactly as the owner said it.")


@dataclass
class OpenOrderPlan:
    customer: dict
    service_input: dict
    out: dict


def _service_input(inp: ImportOpenOrder, customer: dict, items: list[dict]) -> dict:
    """The sales import's input: the customer and each item by id, the quantities as exact text."""
    lines = [{"item_id": item["id"], "quantity": format(line.quantity, "f"),
              "delivered_before_move": format(line.delivered_before_move or Decimal(0), "f")}
             for line, item in zip(inp.items, items)]
    return {"customer_id": customer["id"], "lines": lines, "delivery_date": inp.delivery_date.isoformat(),
            "import_ref": inp.import_ref}


def _call(ctx: Ctx, service: str, service_input: dict) -> dict:
    """One sales import service. A refusal about a line names the card's item field instead of the service's."""
    try:
        return call_service(ctx, "move_in", service, service_input)
    except Refusal as exc:
        field = exc.data.get("field")
        if isinstance(field, str) and field.startswith("lines."):
            data = {**exc.data, "field": "items." + field[len("lines."):]}
            raise Refusal(exc.message, exc.code, exc.options, exc.capability, **data) from None
        raise


def _plan(ctx: Ctx, inp: ImportOpenOrder) -> OpenOrderPlan:
    """The sign-off, the customer and the items by name, then the sales preview of the order."""
    refuse_if_signed_off(ctx)
    customer = find_customer(ctx, inp.customer)
    items = [find_item(ctx, line.item) for line in inp.items]
    service_input = _service_input(inp, customer, items)
    return OpenOrderPlan(customer, service_input, _call(ctx, PREVIEW_SERVICE, service_input))


def _item_text(sh: Shown, entry: dict) -> str:
    """One item line: quantity, item, rate and amount; what was delivered before the move; the list that priced
    it."""
    text = (f"{entry['quantity']} x {entry['item']} @ {sh.unit_price(to_decimal(entry['rate']))} = "
            f"{sh.amount(to_decimal(entry['amount']))}")
    if to_decimal(entry["delivered_before_move"]) > 0:
        text += f", {fmt_qty(to_decimal(entry['delivered_before_move']))} delivered before the move"
    if entry.get("price_list"):
        text += f", at the {entry['price_list']} price list's rate"
    return text


def preview_open_order(ctx: Ctx, inp: ImportOpenOrder) -> Preview:
    """The card: the customer, the old number, each item at its rate and amount, the total and the delivery
    date. Nothing posts. The approval amount is the order's total."""
    plan = _plan(ctx, inp)
    out = plan.out
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, plan.customer))
    sh.line("Old number", out["import_ref"])
    for entry in out["items"]:
        sh.line("Item", _item_text(sh, entry))
    total = to_decimal(out["total"])
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    sh.line("Delivery date", f"{inp.delivery_date:%d %b %Y}")
    sh.book("Nothing posts to the books.")
    sh.title("Import an open sales order")
    token = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=total))


def read_set_open_order(ctx: Ctx, inp: ImportOpenOrder) -> list[tuple[str, str]]:
    """The rows the sales preview read: a change to any of them makes the card stale."""
    rows = {("company", ctx.company_id)}
    rows.update(tuple(row) for row in _plan(ctx, inp).out["read_set"])
    return sorted(rows)


def commit_open_order(ctx: Ctx, inp: ImportOpenOrder, key: str) -> Result:
    """Plan again, then make the order through the sales import service."""
    plan = _plan(ctx, inp)
    out = _call(ctx, IMPORT_SERVICE, plan.service_input)
    sh = Shown(ctx.currency)
    shown = sh.amount(to_decimal(out["total"]), "total", out["number"])
    return Result(f"Imported open order {out['import_ref']} for {out['customer']} as {out['number']}: "
                  f"{shown} {ctx.currency}, for delivery by {inp.delivery_date:%d %b %Y}.",
                  {"number": out["number"], "total": out["total"]}, [shown], sh.amounts)


def open_order_by_key(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract=NAME)


CONTRACT = WriteContract(
    NAME, "move_in", "write",
    "Bring one open sales order from the old system: the customer, each item with its quantity and what "
    "the old system delivered before the move, the delivery date and the old order number. One card for "
    "each order; nothing posts.",
    ImportOpenOrder, preview=preview_open_order, commit=commit_open_order,
    find_by_operation_key=open_order_by_key, read_set=read_set_open_order, amounts=("total",),
    moves_money=False, policy_class="ask")

CONTRACTS = [CONTRACT]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="move_in", place=1500)},
    "uses": [f"{PREVIEW_SERVICE}?", f"{IMPORT_SERVICE}?"],
    "approval_amounts": [NAME],
}
