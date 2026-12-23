"""The value of a receipt line: the order's price less the taxes inside it.

The normal value of some units is the untaxed amount that a bill for the same units at the order's price has: the
units at the order line's net rate, rounded once, less the taxes inside that price as the tax app splits them,
with the order line's taxes and the receipt's date. The rate on the order's day plays no part: a tax that was 0% on
the order and has a rate on the receipt's day is left out too. With no tax in the price on the receipt's day it is
the price. On US books, with the Tax app off, or when the order line's taxes are not known, it is the full price,
and nothing is left out: a receipt is never refused because of a tax.

Units that were billed before they came have their normal value too, unless a standing bill line of the order
line, with units left, claims another tax in the price than the order line has on the receipt's day (its untaxed
amount is not what the order's taxes leave of its amount and units). Then they come in at the lower value of
`line_balance.ahead_value`, and the receipt is its normal value less what they come in lower.

The value goes to stock as a stated value, and the tax it leaves out is kept on the receipt line.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.money import fmt, fmt_qty, quantize, to_decimal
from erpclaw_core.plugins import call_service

from . import line_balance
from .tables import purchase_bill, purchase_bill_line

ZERO = Decimal(0)
BILL_VOUCHER = "supplier_bill"


@dataclass(frozen=True)
class Terms:
    """What an order line's receipt leaves out: the taxes in its price by name (None: nothing is left out, the full
    price goes in), and the names of those in the price for the card."""

    names: tuple | None
    in_price: tuple = ()


@dataclass(frozen=True)
class LineValue:
    value: Decimal
    left_out: Decimal | None
    price: Decimal
    ahead: Decimal = ZERO
    ahead_value: Decimal = ZERO
    ahead_gap: Decimal = ZERO   # what the bills cleared for the units billed first, above their value
    gap_untaxed: bool = False   # those bills claimed no tax at all
    rate_up: bool = False       # those bills claimed the tax of their own day, and the rate went up after


def terms(ctx: Ctx, order_line: dict) -> Terms:
    """The taxes a receipt of this order line leaves out of its value."""
    from .bills import _us_pack_on
    from .order_taxes import of_order_line

    from .order_taxes import _choices

    if _us_pack_on(ctx) or _choices(ctx, ctx.today) is None:
        return Terms(None)
    try:
        _order, line, kept = of_order_line(ctx, order_line["id"])
    except Refusal:
        return Terms(None)
    if kept.names is None:
        return Terms(None)
    if not kept.names:
        return Terms(())  # no tax: nothing to leave out
    in_price = tuple(kept.names)
    if line.get("taxes") is not None:
        ids = json.loads(line["taxes"])
        try:
            rows = call_service(ctx, "purchases", "tax.rates_by_id", {"rate_ids": sorted(set(ids))})["rows"]
            inside = {row["name"] for row in rows if row["price_included"]}
            in_price = tuple(name for name in kept.names if name in inside)
        except Refusal:
            return Terms(None)
    return Terms(tuple(kept.names), in_price)


def untaxed(ctx: Ctx, amount: Decimal, quantity: Decimal, names, when: date, currency: str) -> Decimal | None:
    """An amount less the taxes inside it, as the tax app splits it on a day; None when the tax app cannot say."""
    from .orders import OrderTaxLine, compute_order_tax

    if not names:
        return amount
    try:
        got = compute_order_tax(ctx, [OrderTaxLine(amount, quantity, tuple(names))], when, currency)
    except Refusal:
        return None
    return quantize(got.line_bases[0], currency) if got.line_bases else amount


def worth(ctx: Ctx, rate: Decimal, names, when: date, currency: str):
    """The worth of units not in yet on a bill: the order's price less the taxes the bill claims."""
    def of(quantity: Decimal) -> Decimal:
        price = line_balance.price_of(quantity, rate, currency)
        got = untaxed(ctx, price, quantity, names, when, currency)
        return price if got is None else got
    return of


def _standing_bill_lines(ctx: Ctx, order_line_id: str) -> list[tuple[Decimal, Decimal, Decimal, date]]:
    """Each goods line of a submitted bill on this order line with units left after credits: (its amount, its
    quantity, its untaxed amount from the bill's stored tax rows, the bill's date)."""
    from . import order_tables as ot

    lines = [dict(r) for r in ctx.conn.execute(select(purchase_bill_line).join(
        purchase_bill, (purchase_bill.c.company_id == purchase_bill_line.c.company_id)
        & (purchase_bill.c.id == purchase_bill_line.c.bill_id)).where(
        purchase_bill_line.c.company_id == ctx.company_id, purchase_bill_line.c.order_line_id == order_line_id,
        purchase_bill.c.status == "submitted")).mappings()]
    if not lines:
        return []
    credited: dict[str, Decimal] = {}
    for r in ctx.conn.execute(select(ot.supplier_credit_line.c.bill_line_id, ot.supplier_credit_line.c.quantity).where(
            ot.supplier_credit_line.c.company_id == ctx.company_id,
            ot.supplier_credit_line.c.bill_line_id.in_([ln["id"] for ln in lines]))).all():
        credited[r[0]] = credited.get(r[0], ZERO) + to_decimal(r[1])
    lines = [ln for ln in lines if to_decimal(ln["quantity"] or 0) - credited.get(ln["id"], ZERO) > 0]
    if not lines:
        return []
    days = dict(ctx.conn.execute(select(purchase_bill.c.id, purchase_bill.c.bill_date).where(
        purchase_bill.c.company_id == ctx.company_id,
        purchase_bill.c.id.in_(sorted({ln["bill_id"] for ln in lines})))).all())
    inside: dict[tuple[str, int], Decimal] = {}
    try:
        rows = call_service(ctx, "purchases", "tax.stored_lines_batch", {"vouchers": [
            {"voucher_type": BILL_VOUCHER, "voucher_id": bill_id}
            for bill_id in sorted({ln["bill_id"] for ln in lines})]})["rows"]
    except Refusal:
        rows = []
    for row in rows:
        if row["kind"] == "tax" and row["price_included"]:
            key = (row["voucher_id"], row["line_no"])
            inside[key] = inside.get(key, ZERO) + to_decimal(row["amount"])
    out = []
    for ln in lines:
        amount = to_decimal(ln["amount"])
        out.append((amount, to_decimal(ln["quantity"]), amount - inside.get((ln["bill_id"], ln["line_no"]), ZERO),
                    days[ln["bill_id"]]))
    return out


def line_value(ctx: Ctx, order_line: dict, quantity: Decimal, rate: Decimal, when: date,
               rows: line_balance.LineRows, currency: str, found: Terms | None = None) -> LineValue:
    """The value of a receipt line of `quantity` accepted units, after the order line's rows (which hold the earlier
    lines of the same receipt), and the tax it leaves out."""
    found = terms(ctx, order_line) if found is None else found
    price = line_balance.price_of(quantity, rate, currency)
    if found.names is None:
        return LineValue(price, None, price)

    def normal(units: Decimal) -> Decimal | None:
        return untaxed(ctx, line_balance.price_of(units, rate, currency), units, found.names, when, currency)

    value = normal(quantity)
    if value is None:
        return LineValue(price, None, price)
    now_ = line_balance.figures(rows)
    ahead = min(quantity, max(-now_.u, ZERO))
    if ahead <= 0:
        return LineValue(value, price - value, price)
    own = normal(ahead)
    if own is None:
        return LineValue(value, price - value, price)
    other, own_day = [], []
    for amount, billed, base, day in _standing_bill_lines(ctx, order_line["id"]):
        if untaxed(ctx, amount, billed, found.names, when, currency) != base:
            other.append((amount, base))
            own_day.append(day != when and untaxed(ctx, amount, billed, found.names, day, currency) == base)
    ahead_price = line_balance.price_of(ahead, rate, currency)
    got = line_balance.ahead_value(own=own, price=ahead_price, ahead=ahead, figures_=now_, other=other,
                                   currency=currency)
    value -= own - got
    with_cleared = -now_.o if ahead == -now_.u else quantize(-now_.o * ahead / -now_.u, currency)
    gap = with_cleared - got if other and with_cleared > got else ZERO
    return LineValue(value, price - value, price, ahead, got, gap, all(a == b for a, b in other),
                     bool(own_day) and all(own_day))


def words(item_name: str, accepted_words: str, rate_text: str, line: LineValue, found: Terms, currency: str,
          value_text: str) -> list[tuple[str, str]]:
    """The card rows of one receipt line's value."""
    rows = []
    if line.left_out:
        named = ", ".join(found.in_price or found.names or ())
        named = f" ({named})" if named else ""
        rows.append((item_name, f"{accepted_words} accepted at {rate_text}, less {fmt(line.left_out, currency)} "
                                f"tax in the price{named} = {value_text}"))
    else:
        rows.append((item_name, f"{accepted_words} accepted at {rate_text} = {value_text}"))
    if line.ahead_gap > 0:
        units = fmt_qty(line.ahead)
        gap, came = fmt(line.ahead_gap, currency), fmt(line.ahead_value, currency)
        if line.rate_up:
            rows.append(("Billed first", f"These {units} were billed before with the tax of their bill's day. The "
                                         f"tax in their price went up before they came, so they come in at {came}, "
                                         f"and the {gap} between the two taxes goes to Purchase Price Variance as a "
                                         "cost."))
            return rows
        if line.gap_untaxed:
            said = f"These {units} were billed before without their tax ({gap})."
        else:
            said = f"These {units} were billed before with {gap} less tax than their price holds."
        rows.append(("Billed first", f"{said} They come in at {came}, and {gap} goes to Purchase Price Variance "
                                     "as a cost. If the supplier's bill shows the tax, cancel that bill and record "
                                     "it again with the tax."))
    return rows


def cancel_words(ctx: Ctx, bill_id: str, lines: list[dict]) -> list[str]:
    """What the cancel card of a bill says when goods came in lower because this bill claimed a tax in the price
    that the order line does not have: the next bill that does not claim it leaves that tax in price variance."""
    goods = [ln for ln in lines if ln.get("order_line_id") and ln.get("quantity") is not None]
    if not goods:
        return []
    try:
        rows = call_service(ctx, "purchases", "tax.stored_lines",
                            {"voucher_type": BILL_VOUCHER, "voucher_id": bill_id})["rows"]
    except Refusal:
        return []
    claimed_on = {row["line_no"] for row in rows
                  if row["kind"] == "tax" and row["price_included"] and to_decimal(row["amount"]) != 0}
    out = []
    for ln in goods:
        if ln.get("line_no") not in claimed_on:
            continue
        order_line = {"id": ln["order_line_id"]}
        if terms(ctx, order_line).names != ():
            continue
        value, left = _taken_by_line(ctx, ln)
        if left <= 0:
            continue
        out.append(f"The goods came in at {fmt(value, ctx.currency)} because this bill claimed "
                   f"{fmt(left, ctx.currency)} of tax. If the next bill does not claim it, cancel the receipt and "
                   "receive again before you bill.")
    return out


def _taken_by_line(ctx: Ctx, bill_line: dict) -> tuple[Decimal, Decimal]:
    """The value and the tax left out of the received units one standing bill line takes, by the count of the
    line balance with and without it, each receipt line at its stored amounts over its accepted units."""
    from .order_tables import purchase_receipt_line, supplier_credit_line

    order_line_id = bill_line["order_line_id"]
    rows = line_balance.read(ctx, [order_line_id]).get(order_line_id, line_balance.LineRows())
    if not rows.receipts:
        return ZERO, ZERO
    credited = sum((to_decimal(q) for (q,) in ctx.conn.execute(select(supplier_credit_line.c.quantity).where(
        supplier_credit_line.c.company_id == ctx.company_id,
        supplier_credit_line.c.bill_line_id == bill_line["id"])).all()), ZERO)
    units = to_decimal(bill_line["quantity"]) - credited
    if units <= 0:
        return ZERO, ZERO
    with_it = line_balance.takes(rows)
    without = line_balance.takes(line_balance.changed(rows, bills=(
        line_balance.BillRow(bill_line.get("receipt_line_id"), -units, ZERO),)))
    took = {r.id: (with_it[r.id] - without[r.id], r) for r in rows.receipts
            if with_it[r.id] > without[r.id] and r.accepted > 0}
    if not took:
        return ZERO, ZERO
    held = dict(ctx.conn.execute(select(purchase_receipt_line.c.id, purchase_receipt_line.c.tax_left_out).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.id.in_(list(took)))).all())
    value = left = ZERO
    with localcontext() as context:
        context.prec = 60
        for i, (q, r) in took.items():
            out = to_decimal(held[i]) if held.get(i) is not None else ZERO
            if out <= 0:
                continue
            value += r.value * q / r.accepted
            left += out * q / r.accepted
    return quantize(value, ctx.currency), quantize(left, ctx.currency)
