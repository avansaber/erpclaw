"""Match tolerances for goods lines on supplier bills.

A bill that names ordered goods is checked against what was ordered and
received, before tax. The company row holds two percentages and two flags;
when the company has no row the defaults apply: both percentages zero, a
bill needs no order, a bill needs a receipt. One code covers a quantity
refusal and a price refusal, and both name the figures that failed.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.db import metadata
from erpclaw_core.money import canonical, fmt_qty, to_decimal

CODE = "bill_outside_tolerance"
NEXT_ACTION = "set_match_tolerances"

DEFAULT_QTY_PCT = Decimal("0")
DEFAULT_PRICE_PCT = Decimal("0")
DEFAULT_NEEDS_ORDER = False
DEFAULT_NEEDS_RECEIPT = True

TABLE = "purchase_match_settings"


def read_settings(ctx: Ctx) -> dict:
    """The company match settings, or the defaults when the company has no row.

    Keys: qty_pct and price_pct as Decimal percentages, needs_order and
    needs_receipt as flags. Later readers import this name.
    """
    found = {"qty_pct": DEFAULT_QTY_PCT, "price_pct": DEFAULT_PRICE_PCT,
             "needs_order": DEFAULT_NEEDS_ORDER, "needs_receipt": DEFAULT_NEEDS_RECEIPT}
    table = metadata.tables[TABLE]
    row = ctx.conn.execute(table.select().where(
        table.c.company_id == ctx.company_id)).mappings().first()
    if row is None:
        return found
    row = dict(row)
    if row.get("quantity_percent") is not None:
        found["qty_pct"] = to_decimal(row["quantity_percent"])
    if row.get("price_percent") is not None:
        found["price_pct"] = to_decimal(row["price_percent"])
    if row.get("bill_needs_order") is not None:
        found["needs_order"] = bool(row["bill_needs_order"])
    if row.get("bill_needs_receipt") is not None:
        found["needs_receipt"] = bool(row["bill_needs_receipt"])
    return found


def allowed_qty(base: Decimal, pct: Decimal) -> Decimal:
    """What may be billed: the base plus the percentage, exact."""
    return to_decimal(base) * (Decimal(100) + to_decimal(pct)) / Decimal(100)


def check_quantity(*, item: str, order: str, ordered: Decimal, received: Decimal,
                   billed_before: Decimal, this_bill: Decimal, pct: Decimal) -> Decimal:
    """Refuse when the billed quantity after this bill passes what is allowed.

    The base is what was received, or what was ordered when the bill needs
    no receipt or the line is a service. Returns the allowed quantity.
    """
    base = to_decimal(received)
    allowed = allowed_qty(base, pct)
    after = to_decimal(billed_before) + to_decimal(this_bill)
    if after > allowed:
        raise Refusal(
            f"{item} on {order}: ordered {fmt_qty(ordered)}, received {fmt_qty(received)}, "
            f"billed {fmt_qty(billed_before)}; this bill {fmt_qty(this_bill)}, "
            f"at most {fmt_qty(allowed)} may be billed. "
            "Receive the rest first, or widen the tolerance.",
            CODE, next_action=NEXT_ACTION)
    return allowed


def check_price(*, item: str, order: str, bill_rate: Decimal, base_rate: Decimal,
                pct: Decimal, currency: str, base_word: str = "received at") -> None:
    """Refuse when the bill rate differs from the base rate by more than allowed.

    The base is the receipt value over accepted, else the order net rate.
    """
    rate = to_decimal(bill_rate)
    base = to_decimal(base_rate)
    limit = base * to_decimal(pct) / Decimal(100)
    if abs(rate - base) <= limit:
        return
    shown_rate = canonical(rate, currency)
    shown_base = canonical(base, currency)
    if rate > base:
        shown_allowed = canonical(base + limit, currency)
        bound = f"at most {shown_allowed} may be billed"
    else:
        shown_allowed = canonical(base - limit, currency)
        bound = f"at least {shown_allowed} may be billed"
    raise Refusal(
        f"{item} on {order}: billed at {shown_rate}, {base_word} {shown_base}; "
        f"{bound}. Change the rate, or widen the tolerance.",
        CODE, next_action=NEXT_ACTION)


def verdict(*, billed_after: Decimal, base: Decimal, received: bool = True) -> str:
    """The card verdict for a goods line inside the tolerance."""
    word = "received" if received else "ordered"
    return f"within the tolerance: billed {fmt_qty(billed_after)} of {fmt_qty(base)} {word}"
