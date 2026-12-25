"""The taxes on a purchase order's lines.

Each order line keeps the ids of its tax rates as JSON text, "[]" for none, and its amount less the taxes
included in its price. An id is read back as the tax's name of today, so a renamed tax stays on its line, and
the rate then follows the document's date. A stored tax that cannot be used on that date is refused: no other
tax is ever taken for it. An order made before the lines kept their taxes holds nothing there. When such an
order carries tax, the names come from the approved card that made it, and only when they are tax names of the
books and give the order's stored figures to the cent; else they are not known. An order without tax has no
tax to keep.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.masters import match_noted, normalise_name
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import call_service

from . import order_tables as ot
from . import progress as pg
from . import tables as t


@dataclass(frozen=True)
class LineTax:
    """One order line's taxes by today's names, None where the books cannot know them, and its amount less the
    taxes included in its price (its amount when they are not known)."""

    names: list[str] | None
    untaxed: Decimal

    def holds_tax(self, amount: Decimal) -> bool:
        return self.untaxed != amount


def _choices(ctx: Ctx, day: dt.date) -> list[str] | None:
    """The purchase taxes that can be used on a day; None with the tax plugin off."""
    try:
        return call_service(ctx, "purchases", "tax.choices_on",
                            {"date": day.isoformat(), "side": "purchase"})["names"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None


def tax_names(ctx: Ctx, said, day: dt.date) -> list[str]:
    """The taxes said for one line, each once and spelled as the books spell it. A name the books cannot place
    stays as said, so the tax service answers for it."""
    names = [name.strip() for name in said or [] if name.strip()]
    if not names:
        return []
    known = _choices(ctx, day)
    if known is None:
        return names
    out: list[str] = []
    for name in names:
        try:
            name = match_noted(ctx, [{"name": one} for one in known], name, "tax")["name"]
        except Refusal:
            pass
        if name not in out:
            out.append(name)
    return out


@dataclass(frozen=True)
class HeldTax:
    """What an item holds for purchases: its taxes by name (none is "no tax") and the id of the row that holds
    them, which a waiting card reads."""

    names: list[str]
    row_id: str


def held_taxes(ctx: Ctx, item_ids: list[str], day: dt.date) -> dict[str, HeldTax]:
    """The taxes the items hold for purchases, by item id, as of an order's day; an item that holds nothing is
    not in it. Empty with the Tax app off. A held tax that cannot be used is refused, naming the item."""
    ids = sorted(set(item_ids))
    if not ids:
        return {}
    try:
        found = call_service(ctx, "purchases", "tax.purchase_taxes", {"item_ids": ids, "day": day.isoformat()})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {}
    return {row["item_id"]: HeldTax(row["names"], row["row_id"]) for row in found["rows"]}


def held_words(names: list[str]) -> str:
    return ", ".join(names) if names else "no tax"


def encoded(ids: list[str] | tuple[str, ...]) -> str:
    """A line's taxes as the order line stores them."""
    return json.dumps(list(ids))


def _current_names(ctx: Ctx, ids: list[str]) -> dict[str, str]:
    """Each stored tax rate id to the name its tax has today."""
    if not ids:
        return {}
    found = call_service(ctx, "purchases", "tax.rates_by_id", {"rate_ids": sorted(set(ids))})
    return {row["id"]: row["name"] for row in found["rows"]}


def check_usable(ctx: Ctx, names: list[str], day: dt.date, number: str, line_no: int, field: str) -> None:
    """Refuse a kept tax that cannot be used on the day, naming its order line: another tax with a near name
    must never stand in for it. With the tax plugin off no kept tax can be used."""
    known = _choices(ctx, day)
    if known is None:
        if names:
            raise Refusal(f"{number} line {line_no} has the tax {', '.join(names)}, and the Tax app is switched "
                          "off. Switch the Tax app on, or say the line has no tax.", "order_tax_app_off",
                          field=field)
        return
    for name in names:
        if name not in known:
            raise Refusal(f"{number} line {line_no} has the tax {name}, which is switched off or not valid on "
                          f"{day:%d %b %Y}. Name the taxes for that line, or [] for none.", "order_tax_unusable",
                          field=field)


def _from_card(ctx: Ctx, order: dict, lines: list[dict]) -> dict[int, LineTax]:
    """The taxes the card that made this order named, by line number; empty unless they are tax names of the
    books and give its figures."""
    from .orders import OrderTaxLine, compute_order_tax

    args = ctx.conn.execute(select(m.approval.c.args_json).where(
        m.approval.c.company_id == ctx.company_id, m.approval.c.contract == "create_purchase_order",
        m.approval.c.operation_key == order["operation_key"],
        m.approval.c.status == "consumed")).scalar_one_or_none()
    if args is None:
        return {}
    sent = json.loads(args)["lines"]
    if [int(line["line_no"]) for line in lines] != list(range(1, len(sent) + 1)):
        return {}
    known = _choices(ctx, order["order_date"])
    if known is None:
        return {}
    spelled = {normalise_name(name): name for name in known}
    names: list[list[str]] = []
    for line in sent:
        said = [normalise_name(name) for name in line.get("taxes") or [] if name.strip()]
        if any(name not in spelled for name in said):
            return {}
        names.append(list(dict.fromkeys(spelled[name] for name in said)))
    try:
        taxed = compute_order_tax(
            ctx, [OrderTaxLine(to_decimal(line["amount"]), to_decimal(line["quantity"]), tuple(taxes))
                  for line, taxes in zip(lines, names)], order["order_date"], order["currency"])
    except Refusal:
        return {}
    if (taxed.untaxed, taxed.tax_total) != (to_decimal(order["untaxed"]), to_decimal(order["tax"])):
        return {}
    return {n: LineTax(taxes, base) for n, (taxes, base) in enumerate(zip(names, taxed.line_bases), 1)}


def line_taxes(ctx: Ctx, order: dict, lines: list[dict]) -> dict[int, LineTax]:
    """Each line's taxes by line number."""
    stored = {int(line["line_no"]): json.loads(line["taxes"]) for line in lines if line["taxes"] is not None}
    names = _current_names(ctx, [tax_id for ids in stored.values() for tax_id in ids])
    made: dict[int, LineTax] = {}
    if len(stored) != len(lines) and to_decimal(order["tax"]) != 0:
        made = _from_card(ctx, order, lines)
    out: dict[int, LineTax] = {}
    for line in lines:
        n, amount = int(line["line_no"]), to_decimal(line["amount"])
        if n in stored:
            held = [names.get(tax_id) for tax_id in stored[n]]
            untaxed = amount if line["untaxed"] is None else to_decimal(line["untaxed"])
            out[n] = LineTax(None if None in held else held, untaxed)
        elif to_decimal(order["tax"]) == 0:
            out[n] = LineTax([], amount)
        else:
            out[n] = made.get(n) or LineTax(None, amount)
    return out


def zero_tax_names(ctx: Ctx, order: dict, line: dict, kept: LineTax) -> LineTax:
    """The taxes the card named for an older order line whose taxes all came out 0% on the order's day, where
    `line_taxes` holds none because the order's tax total is 0. Only the words of a US bill read this: what a
    bill takes from the order line is still decided by `line_taxes`. The line itself when it is not such a line,
    or when the card does not give its taxes."""
    if line["taxes"] is not None or kept.names != [] or to_decimal(order["tax"]) != 0:
        return kept
    made = _from_card(ctx, order, pg.order_lines(ctx, order["id"])).get(int(line["line_no"]))
    return made if made is not None and made.names else kept


def tax_kinds(ctx: Ctx, order: dict, line: dict, kept: LineTax) -> tuple[bool, bool] | None:
    """Whether a line's taxes are in its price and whether any is added on top of it, as (in the price, on top);
    None when the books cannot tell. A line with stored tax ids asks each tax row, so a tax whose rate was set
    after the order, or that is switched off now, is told by its mark and not by its amount. An older line is
    worked out tax by tax on the order's day: a tax that changes the amount before tax is in the price, one
    that adds an amount is on top, and one that does neither (a rate of 0%) or is refused cannot be told. One
    tax that cannot be told makes the whole line so."""
    from .orders import OrderTaxLine, compute_order_tax

    if kept.names is None:
        return None
    in_price = on_top = False
    if line["taxes"] is not None:
        ids = json.loads(line["taxes"])
        rows = call_service(ctx, "purchases", "tax.rates_by_id", {"rate_ids": sorted(set(ids))})["rows"]
        marks = {row["id"]: bool(row["price_included"]) for row in rows}
        if not ids or any(tax_id not in marks for tax_id in ids):
            return None
        for tax_id in ids:
            in_price, on_top = in_price or marks[tax_id], on_top or not marks[tax_id]
        return in_price, on_top
    amount = to_decimal(line["amount"])
    for name in kept.names:
        try:
            taxed = compute_order_tax(ctx, [OrderTaxLine(amount, to_decimal(line["quantity"]), (name,))],
                                      order["order_date"], order["currency"])
        except Refusal:
            return None
        if taxed.untaxed != amount:
            in_price = True
        elif taxed.tax_total != 0:
            on_top = True
        else:
            return None
    return in_price, on_top


def of_order_line(ctx: Ctx, order_line_id: str) -> tuple[dict, dict, LineTax]:
    """One order line by id: its order, its row and its taxes."""
    line = dict(ctx.conn.execute(select(ot.purchase_order_line).where(
        ot.purchase_order_line.c.company_id == ctx.company_id,
        ot.purchase_order_line.c.id == order_line_id)).mappings().one())
    order = dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.id == line["order_id"])).mappings().one())
    taxes = line_taxes(ctx, order, pg.order_lines(ctx, order["id"]))[int(line["line_no"])]
    return order, line, taxes
