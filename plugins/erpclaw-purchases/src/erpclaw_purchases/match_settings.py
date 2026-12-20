"""The match tolerances: how far a supplier bill may stand above its order.

A company row holds two percentages and two flags; when the company has
no row the defaults apply: both percentages zero, a bill needs no order,
a bill needs a receipt. A card sets only the fields sent and shows every
field old to new; when a percent rises above 20 the card warns. The
settings post nothing: they only widen or narrow later match checks.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Amount, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import PLAIN, to_decimal

from . import order_tables as ot
from .match import (DEFAULT_NEEDS_ORDER, DEFAULT_NEEDS_RECEIPT, DEFAULT_PRICE_PCT,
                    DEFAULT_QTY_PCT)

NAME = "set_match_tolerances"
BOOK_LINE = "Nothing is posted."
WARN_ABOVE = Decimal(20)
PERCENT_MAX = Decimal(1000)


def _plain_percent(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("A tolerance is a plain percent from 0 to 1000.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("A tolerance is a plain percent from 0 to 1000.")
    return value


Percent = Annotated[Decimal, BeforeValidator(_plain_percent), WithJsonSchema({"type": "string"})]


class SetMatchTolerances(Input):
    quantity_percent: Percent | None = Field(
        default=None, description="How far above the base quantity a bill may go, e.g. 50.")
    price_percent: Percent | None = Field(
        default=None, description="How far above the base rate a bill may go, e.g. 10.")
    bill_needs_order: bool | None = Field(
        default=None, description="True when every goods line must name an order.")
    bill_needs_receipt: bool | None = Field(
        default=None, description="False when a stock line may bill with nothing received.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Settings post nothing, so they take no posting date."""
        return True


def _check_percent(raw: Decimal, field_path: str) -> tuple[Decimal, str]:
    """A percent from 0 to 1000 with at most 2 places, with its stored spelling."""
    value = to_decimal(raw)
    places = -value.as_tuple().exponent if isinstance(value.as_tuple().exponent, int) \
        and value.as_tuple().exponent < 0 else 0
    if not value.is_finite() or value < 0 or value > PERCENT_MAX or places > 2:
        raise Refusal("A tolerance is a percent from 0 to 1000, with at most 2 decimal places.",
                      "bad_percent", field=field_path)
    return value, "0" if value == 0 else format(value.normalize(), "f")


@dataclass(frozen=True)
class TolerancePlan:
    """The stored values with the sent ones laid over them."""
    old_qty: Decimal
    old_price: Decimal
    old_needs_order: bool
    old_needs_receipt: bool
    new_qty: Decimal
    new_price: Decimal
    new_needs_order: bool
    new_needs_receipt: bool
    qty_spelling: str
    price_spelling: str
    read_set: tuple


def _stored(ctx: Ctx) -> dict | None:
    row = ctx.conn.execute(select(ot.purchase_match_settings).where(
        ot.purchase_match_settings.c.company_id == ctx.company_id)).mappings().first()
    return dict(row) if row is not None else None


def _plan(ctx: Ctx, inp: SetMatchTolerances) -> TolerancePlan:
    row = _stored(ctx)
    old_qty = to_decimal(row["quantity_percent"]) if row is not None else DEFAULT_QTY_PCT
    old_price = to_decimal(row["price_percent"]) if row is not None else DEFAULT_PRICE_PCT
    old_order = bool(row["bill_needs_order"]) if row is not None else DEFAULT_NEEDS_ORDER
    old_receipt = bool(row["bill_needs_receipt"]) if row is not None else DEFAULT_NEEDS_RECEIPT
    if all(getattr(inp, name) is None for name in
           ("quantity_percent", "price_percent", "bill_needs_order", "bill_needs_receipt")):
        raise Refusal("No tolerance was sent, so nothing changes.", "nothing_to_change")
    if inp.quantity_percent is None:
        new_qty, qty_spelling = old_qty, _percent_text(old_qty)
    else:
        new_qty, qty_spelling = _check_percent(inp.quantity_percent, "quantity_percent")
    if inp.price_percent is None:
        new_price, price_spelling = old_price, _percent_text(old_price)
    else:
        new_price, price_spelling = _check_percent(inp.price_percent, "price_percent")
    new_order = old_order if inp.bill_needs_order is None else bool(inp.bill_needs_order)
    new_receipt = old_receipt if inp.bill_needs_receipt is None else bool(inp.bill_needs_receipt)
    if (new_qty, new_price, new_order, new_receipt) == (old_qty, old_price, old_order, old_receipt):
        raise Refusal("The match tolerances are already as asked; nothing was saved.", "nothing_to_change")
    bound = sorted({("company", ctx.company_id), (ot.purchase_match_settings.name, ctx.company_id)})
    return TolerancePlan(old_qty, old_price, old_order, old_receipt, new_qty, new_price,
                         new_order, new_receipt, qty_spelling, price_spelling, tuple(bound))


def _yesno(flag: bool) -> str:
    return "yes" if flag else "no"


def _percent_text(value: Decimal) -> str:
    return "0" if value == 0 else format(value.normalize(), "f")


def preview(ctx: Ctx, inp: SetMatchTolerances) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Quantity tolerance", f"{_percent_text(plan.old_qty)}% → {_percent_text(plan.new_qty)}%")
    sh.line("Price tolerance", f"{_percent_text(plan.old_price)}% → {_percent_text(plan.new_price)}%")
    sh.line("Bill needs order", f"{_yesno(plan.old_needs_order)} → {_yesno(plan.new_needs_order)}")
    sh.line("Bill needs receipt", f"{_yesno(plan.old_needs_receipt)} → {_yesno(plan.new_needs_receipt)}")
    sh.book(BOOK_LINE)
    for old, new in ((plan.old_qty, plan.new_qty), (plan.old_price, plan.new_price)):
        if new > old and new > WARN_ABOVE:
            sh.warning(f"Bills may now be above the order by up to {_percent_text(new)}%.")
    sh.title("Set match tolerances")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set(ctx: Ctx, inp: SetMatchTolerances) -> list[tuple[str, str]]:
    return list(_plan(ctx, inp).read_set)


def _result(plan: TolerancePlan) -> Result:
    order_words = "needs an order" if plan.new_needs_order else "needs no order"
    receipt_words = "needs a receipt" if plan.new_needs_receipt else "needs no receipt"
    text = (f"Match tolerances are now quantity {_percent_text(plan.new_qty)}%, price "
            f"{_percent_text(plan.new_price)}%; a bill {order_words} and {receipt_words}.")
    return Result(text, {"quantity_percent": plan.qty_spelling, "price_percent": plan.price_spelling,
                         "bill_needs_order": plan.new_needs_order,
                         "bill_needs_receipt": plan.new_needs_receipt})


def commit(ctx: Ctx, inp: SetMatchTolerances, key: str) -> Result:
    plan = _plan(ctx, inp)
    if _stored(ctx) is None:
        ctx.conn.execute(ot.purchase_match_settings.insert().values(
            company_id=ctx.company_id, quantity_percent=plan.qty_spelling,
            price_percent=plan.price_spelling, bill_needs_order=plan.new_needs_order,
            bill_needs_receipt=plan.new_needs_receipt, updated_at=now()))
    else:
        ot._store_match_settings(ctx.conn, ctx.company_id, plan.qty_spelling, plan.price_spelling,
                                 plan.new_needs_order, plan.new_needs_receipt, now())
    audit(ctx, NAME, ot.purchase_match_settings.name, ctx.company_id,
          detail={"quantity_percent": plan.qty_spelling, "price_percent": plan.price_spelling})
    return _result(plan)


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """Committed settings by their operation key, from the outcome row (no key is stored)."""
    from erpclaw_core import models as m

    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(dict(row)["result_json"])
    return Result(result.get("text") or "", result.get("data") or {},
                  result.get("figures") or [],
                  [Amount(**entry) for entry in result.get("amounts") or []])


SET_MATCH_TOLERANCES = WriteContract(
    NAME, "purchases", "write",
    "Set how far a supplier bill may stand above its order: the quantity and price percents, "
    "and whether a bill needs an order and a receipt.",
    SetMatchTolerances, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=_by_key, amounts=(), moves_money=False, policy_class="ask",
    no_date_reason={"en": "setting match tolerances posts nothing; it only widens or narrows later checks."})

CONTRACTS = [SET_MATCH_TOLERANCES]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="purchases", place=500)}}
