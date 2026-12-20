"""Hand an open opportunity to Sales quotes for pricing and storage."""
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema

from erpclaw_core import ledger
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, state_token
from erpclaw_core.items import item_allows
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty
from erpclaw_core.plugins import call_service

from ..tables import lead, opportunity
from . import Name, by_id, read_links, write
from .opportunity import OpportunityNumber, find_opportunity, require_open


def _no_float(value):
    if isinstance(value, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return value


class EstimateLine(Input):
    item: Name
    quantity: Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=18, decimal_places=4),
                        WithJsonSchema({"type": "number"})]
    rate: Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                    WithJsonSchema({"type": "number", "exclusiveMinimum": 0})] | None = None


class OpportunityEstimate(OpportunityNumber):
    items: list[EstimateLine] = Field(min_length=1, max_length=20)
    valid_days: int | None = Field(default=None, ge=1, le=365)
    valid_till: date | None = None


def _estimate_input(ctx, inp):
    row = find_opportunity(ctx, inp.opportunity)
    require_open(row)
    customer_id = row["customer_id"]
    linked_lead = None
    if customer_id is None:
        linked_lead = by_id(ctx, lead, row["lead_id"])
        customer_id = linked_lead["customer_id"]
    if customer_id is None:
        raise Refusal(f"Opportunity {row['number']} has no customer yet. Convert its lead first.", "crm_no_customer")

    items = []
    for index, line in enumerate(inp.items):
        item = find_item(ctx, line.item)
        item_allows(ctx, item, "sell", field=f"items.{index}.item")
        items.append({"item_id": item["id"], "quantity": format(line.quantity, "f"),
                      "rate": format(line.rate, "f") if line.rate is not None else None})
    return row, linked_lead, {"customer_id": customer_id, "items": items, "valid_days": inp.valid_days,
                              "valid_till": inp.valid_till.isoformat() if inp.valid_till is not None else None}


def _preview(ctx, inp):
    row, _, fields = _estimate_input(ctx, inp)
    quote = call_service(ctx, "crm", "sales_quotes.preview_make_estimate", fields)
    shown = Shown(ctx.currency)
    shown.title("Make an estimate for an opportunity")
    shown.line("Opportunity", f"{row['number']} {row['title']}")
    shown.line("Customer", quote["customer"])
    for line in quote["lines"]:
        quantity = fmt_qty(Decimal(line["quantity"]))
        rate = shown.unit_price(Decimal(line["rate"]))
        amount = shown.amount(Decimal(line["amount"]))
        shown.line("Item", f"{quantity} x {line['item']} @ {rate} = {amount}")
    shown.line("Total", f"{shown.amount(Decimal(quote['total']))} {ctx.currency}")
    shown.line("Valid till", f"{date.fromisoformat(quote['valid_till']):%d %b %Y}")
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(row["id"], quote))


def _read_set(ctx, inp):
    row, linked_lead, fields = _estimate_input(ctx, inp)
    return [*read_links(ctx, (opportunity, row), (lead, linked_lead)),
            ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"]),
            ("party", fields["customer_id"]), *[("item", line["item_id"]) for line in fields["items"]]]


def _commit(ctx, inp, key):
    row, _, fields = _estimate_input(ctx, inp)
    quote = call_service(ctx, "crm", "sales_quotes.make_estimate", {**fields, "operation_key": key})
    ctx.conn.execute(opportunity.update().where(opportunity.c.company_id == ctx.company_id,
                                                opportunity.c.id == row["id"])
                     .values(latest_estimate_id=quote["id"], latest_estimate_number=quote["number"]))
    shown = Shown(ctx.currency)
    total = f"{shown.amount(Decimal(quote['total']), 'total', quote['number'])} {ctx.currency}"
    valid_till = date.fromisoformat(quote["valid_till"])
    return Result(f"Saved estimate {quote['number']} for opportunity {row['number']}: "
                  f"{total}, valid till {valid_till:%d %b %Y}.", quote, [total], shown.amounts)


CONTRACTS = [
    write("make_estimate_for_opportunity", "Make an estimate for an open opportunity with a customer.",
          OpportunityEstimate, _preview, _commit, _read_set, amounts=("total",)),
]
