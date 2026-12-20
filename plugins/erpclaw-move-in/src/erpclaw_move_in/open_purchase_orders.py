"""Open purchase orders from the old system, one card for each order.

``import_movein_open_purchase_order`` brings one purchase order the old system still had open: the supplier
and the items by name, each item's quantity and the old order's rate, a service item's expense account, the
delivery date and the old order number. The purchases plugin makes the order through its import services; this
module names nothing of the purchases plugin but those services.

Only an order the old system has neither received nor billed any of comes in: a line with goods received or
billed before the move is refused, and the owner enters that order by hand. Nothing posts.

Check order: the sign-off, the supplier, the items, then the purchases preview.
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
from erpclaw_core.masters import find_item, find_supplier
from erpclaw_core.money import to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from .batches import refuse_if_signed_off

NAME = "import_movein_open_purchase_order"
PREVIEW_SERVICE = "purchases.preview_import_purchase_order"
IMPORT_SERVICE = "purchases.import_purchase_order"

Positive = Annotated[Decimal, BeforeValidator(no_float), Field(gt=0, max_digits=18, decimal_places=4),
                     WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]
BeforeMove = Annotated[Decimal, BeforeValidator(no_float), Field(ge=0, max_digits=18, decimal_places=4),
                       WithJsonSchema({"type": "number", "minimum": 0})]


class OpenPurchaseOrderItem(Input):
    item: str = Field(max_length=200, description="Item name exactly as the owner said it.")
    quantity: Positive = Field(description="How many were ordered from the supplier, exactly as the owner said.")
    rate: Positive = Field(description="The unit rate on the old order, in books currency.")
    account: str | None = Field(
        default=None, max_length=200,
        description=("The expense account for a service line, as the owner named it: its name in the owner's words "
                     "(e.g. rent), or its number if the owner said one. Never send the number and the name together. "
                     "You may choose the expense account that fits the owner's words; the card shows it."))
    received_before_move: BeforeMove | None = Field(
        default=None, description="How many the old system received already. Leave out when none.")
    billed_before_move: BeforeMove | None = Field(
        default=None, description="How many the old system billed already. Leave out when none.")


class ImportOpenPurchaseOrder(Input):
    supplier: str = Field(max_length=200, description="Supplier name exactly as the owner said it.")
    items: list[OpenPurchaseOrderItem] = Field(min_length=1, max_length=20)
    delivery_date: date = Field(description="When the supplier should deliver (ISO).")
    import_ref: str = Field(min_length=1, max_length=60,
                            description="The order's number in the old system, exactly as the owner said it.")


@dataclass
class OpenPurchaseOrderPlan:
    service_input: dict
    out: dict


def _exact(value: Decimal | None) -> str:
    return format(value if value is not None else Decimal(0), "f")


def _service_input(inp: ImportOpenPurchaseOrder, supplier: dict, items: list[dict]) -> dict:
    """The purchases import's input: the supplier and each item by id, the figures as exact text."""
    lines = [{"item_id": item["id"], "quantity": _exact(line.quantity), "rate": _exact(line.rate),
              "account": line.account, "received_before_move": _exact(line.received_before_move),
              "billed_before_move": _exact(line.billed_before_move)}
             for line, item in zip(inp.items, items)]
    return {"supplier_id": supplier["id"], "lines": lines, "delivery_date": inp.delivery_date.isoformat(),
            "import_ref": inp.import_ref}


def _call(ctx: Ctx, service: str, service_input: dict) -> dict:
    """One purchases import service. A refusal about a line names the card's item field instead of the
    service's."""
    try:
        return call_service(ctx, "move_in", service, service_input)
    except Refusal as exc:
        field = exc.data.get("field")
        if isinstance(field, str) and field.startswith("lines."):
            data = {**exc.data, "field": "items." + field[len("lines."):]}
            raise Refusal(exc.message, exc.code, exc.options, exc.capability, **data) from None
        raise


def _plan(ctx: Ctx, inp: ImportOpenPurchaseOrder) -> OpenPurchaseOrderPlan:
    """The sign-off, the supplier and the items by name, then the purchases preview of the order."""
    refuse_if_signed_off(ctx)
    supplier = find_supplier(ctx, inp.supplier)
    items = [find_item(ctx, line.item) for line in inp.items]
    service_input = _service_input(inp, supplier, items)
    return OpenPurchaseOrderPlan(service_input, _call(ctx, PREVIEW_SERVICE, service_input))


def _item_text(sh: Shown, entry: dict) -> str:
    """One item line: quantity, item, rate and amount; a service line's expense account."""
    text = (f"{entry['quantity']} x {entry['item']} @ {sh.unit_price(to_decimal(entry['rate']))} = "
            f"{sh.amount(to_decimal(entry['amount']))}")
    if entry.get("account"):
        text += f", account {entry['account']}"
    return text


def preview_open_purchase_order(ctx: Ctx, inp: ImportOpenPurchaseOrder) -> Preview:
    """The card: the supplier, the old number, each item at its rate and amount, the total, the delivery date
    and the warehouses. Nothing posts. The approval amount is the order's total."""
    out = _plan(ctx, inp).out
    sh = Shown(ctx.currency)
    sh.line("Supplier", out["supplier"])
    sh.line("Old number", out["import_ref"])
    for entry in out["items"]:
        sh.line("Item", _item_text(sh, entry))
    total = to_decimal(out["total"])
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    sh.line("Delivery date", f"{inp.delivery_date:%d %b %Y}")
    houses = sorted({entry["warehouse"] for entry in out["items"] if entry.get("warehouse")})
    if houses:
        sh.line("Warehouse", ", ".join(houses))
    sh.book("Nothing posts to the books.")
    for text in out.get("warnings") or []:
        sh.warning(text)
    sh.title("Import an open purchase order")
    token = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=total))


def read_set_open_purchase_order(ctx: Ctx, inp: ImportOpenPurchaseOrder) -> list[tuple[str, str]]:
    """The rows the purchases preview read: a change to any of them makes the card stale."""
    rows = {("company", ctx.company_id)}
    rows.update(tuple(row) for row in _plan(ctx, inp).out["read_set"])
    return sorted(rows)


def commit_open_purchase_order(ctx: Ctx, inp: ImportOpenPurchaseOrder, key: str) -> Result:
    """Plan again, then make the order through the purchases import service."""
    plan = _plan(ctx, inp)
    out = _call(ctx, IMPORT_SERVICE, plan.service_input)
    sh = Shown(ctx.currency)
    shown = sh.amount(to_decimal(out["total"]), "total", out["number"])
    return Result(f"Imported open purchase order {out['import_ref']} from {out['supplier']} as {out['number']}: "
                  f"{shown} {ctx.currency}, for delivery by {inp.delivery_date:%d %b %Y}.",
                  {"number": out["number"], "total": out["total"]}, [shown], sh.amounts)


def open_purchase_order_by_key(ctx: Ctx, key: str) -> Result | None:
    return committed_result(ctx, key, contract=NAME)


CONTRACT = WriteContract(
    NAME, "move_in", "write",
    "Bring one open purchase order from the old system: the supplier, each item with its quantity and rate, the "
    "delivery date and the old order number. Only an order the old system has neither received nor billed any "
    "of. One card for each order; nothing posts.",
    ImportOpenPurchaseOrder, preview=preview_open_purchase_order, commit=commit_open_purchase_order,
    find_by_operation_key=open_purchase_order_by_key, read_set=read_set_open_purchase_order, amounts=("total",),
    moves_money=False, policy_class="ask")

CONTRACTS = [CONTRACT]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="move_in", place=1510)},
    "uses": [f"{PREVIEW_SERVICE}?", f"{IMPORT_SERVICE}?"],
    "approval_amounts": [NAME],
}
