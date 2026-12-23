"""Match tolerances for goods lines on supplier bills.

A bill that names ordered goods is checked against what was ordered and
received, before tax. The company row holds two percentages and two flags;
when the company has no row the defaults apply: both percentages zero, a
bill needs no order, a bill needs a receipt. One code covers a quantity
refusal and a price refusal, and both name the figures that failed.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.db import metadata
from erpclaw_core.money import fmt_qty, fmt_rate, quantize, to_decimal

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


def own_rate(order_line: dict) -> Decimal:
    """An order line's own rate less its discount, rounded half up to four places."""
    rate = to_decimal(order_line.get("rate") or 0)
    discount = to_decimal(order_line.get("discount_percent") or 0)
    with localcontext() as context:
        context.prec = 60
        return (rate * (Decimal(100) - discount) / Decimal(100)).quantize(Decimal("0.0001"),
                                                                           rounding=ROUND_HALF_UP)


def check_price(*, item: str, order: str, bill_rate: Decimal, base_rate: Decimal,
                pct: Decimal, currency: str, base_word: str = "ordered at",
                quantity: Decimal | None = None, own: Decimal | None = None) -> None:
    """Refuse when the bill rate is off both bases of the order line by more than allowed.

    The bases are the order line's net rate (`base_rate`) and its own rate less
    its discount (`own`). A line passes inside the percentage of one of them,
    or when its amount is the very amount one of them gives for its quantity.
    So a bill at the order's own price always passes, also at 0%.
    """
    rate = to_decimal(bill_rate)
    bases = [to_decimal(base_rate)]
    if own is not None and to_decimal(own) not in bases:
        bases.append(to_decimal(own))
    share = to_decimal(pct) / Decimal(100)
    for base in bases:
        if abs(rate - base) <= base * share:
            return
    if quantity is not None:
        qty = to_decimal(quantity)
        with localcontext() as context:
            context.prec = 60
            amount = quantize(qty * rate, currency)
            if any(amount == quantize(qty * base, currency) for base in bases):
                return
    shown_rate = fmt_rate(rate, currency)
    shown_base = " or ".join(fmt_rate(base, currency) for base in bases)
    if rate > max(bases):
        shown_allowed = fmt_rate(max(base + base * share for base in bases), currency)
        bound = f"at most {shown_allowed} may be billed"
    else:
        shown_allowed = fmt_rate(min(base - base * share for base in bases), currency)
        bound = f"at least {shown_allowed} may be billed"
    raise Refusal(
        f"{item} on {order}: billed at {shown_rate}, {base_word} {shown_base}; "
        f"{bound}. Change the rate, or widen the tolerance.",
        CODE, next_action=NEXT_ACTION)


def verdict(*, billed_after: Decimal, base: Decimal, received: bool = True) -> str:
    """The card verdict for a goods line inside the tolerance."""
    word = "received" if received else "ordered"
    return f"within the tolerance: billed {fmt_qty(billed_after)} of {fmt_qty(base)} {word}"
