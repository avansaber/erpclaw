"""Selling price lists: named rates per item, and the list a customer buys at.

An item keeps one standard rate on its own record. A price list names a
different rate for an item (`set_item_price`, which makes the list when the
owner names a new one); a customer buys at one list's rates
(`set_customer_price_list`), or at no list. `list_item_prices` reads the
rates back. Lists live in the books currency only, so no card takes a
currency, and setting a rate or a link posts nothing.

The rate pick is one function, `list_rate`: the customer's list rate for the
item, else the item's standard rate. Every sales document that prices a line
the person gave no rate for asks it (through `s.price_lines`): orders,
invoices, quotes, repeating invoices, the till and a service visit. An invoice
from an order bills the order's rates, a converted estimate keeps its quoted
rates, and a repeating invoice that exists keeps the rate it stored.

The books keep no old list prices: a rate set again replaces the old one and
notes the day. A document with a past date therefore uses the price of today,
and `price_change_words` tells the person when that price changed after the
date.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (Contract, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract,
                                    state_token)
from erpclaw_core.db import Runtime
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.money import PLAIN, fmt_rate, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.text import same_text
from erpclaw_core.units import LineUnits, price_in_stock_units

from . import tables as t


# The runtime role's rights on the price tables, exactly what this module
# writes: setting a rate again updates the rate and its mark
# (`commit_item_price`), and a rate row is never removed; linking a customer
# again moves the link to the new list, and clearing the link deletes its row
# (`commit_customer_price`). A list itself is only ever added.
t.item_price.info["runtime"] = Runtime(insert=True, update=("rate", "updated_at"))
t.customer_price.info["runtime"] = Runtime(insert=True, update=("price_list_id",), delete=True)


def _not_named(value: object) -> bool:
    """A flag the caller did not set: left out of the card's fields."""
    return not value


def _rate_text(value):
    """A rate as text: exact decimal text stays as sent, a whole number or a Decimal keeps its exact spelling;
    a float, a true/false value or anything else is refused by the schema, and the code refuses what is not
    a rate."""
    if isinstance(value, bool):
        raise ValueError("a rate is exact decimal text, never true or false")
    if isinstance(value, float):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    raise ValueError("a rate is exact decimal text, e.g. 25.00")


def _parse_rate(ctx: Ctx, value: str) -> Decimal:
    """The owner's rate: plain decimal text, above zero, at most four places, below 10^15 units. Anything else
    is refused with `bad_amount`."""
    text = value.strip()
    if not PLAIN.match(text):
        raise Refusal(f"'{value}' is not a plain decimal rate.", "bad_amount", field="rate")
    rate = to_decimal(text)
    if rate <= 0:
        raise Refusal("The rate must be more than zero.", "bad_amount", field="rate")
    if -rate.as_tuple().exponent > 4:
        raise Refusal(f"The rate holds more than four decimal places: '{text}'.", "bad_amount", field="rate")
    if rate.adjusted() >= 15:
        raise Refusal("The rate is too large.", "bad_amount", field="rate")
    return rate


def _all_lists(ctx: Ctx) -> list[dict]:
    """Every price list of the company, by name."""
    return [dict(r) for r in ctx.conn.execute(select(t.price_list).where(
        t.price_list.c.company_id == ctx.company_id).order_by(t.price_list.c.name)).mappings()]


def _find_list(ctx: Ctx, said: str) -> dict | None:
    """The list the name means: the raw name first, else the one name that reads the same; None when no list
    does. More than one reading the same is refused, since only the raw name tells them apart."""
    rows = _all_lists(ctx)
    exact = [r for r in rows if r["name"] == said]
    if exact:
        return exact[0]
    named = [r for r in rows if same_text(said, r["name"])]
    if len(named) == 1:
        return named[0]
    if named:
        names = sorted(r["name"] for r in named)
        raise Refusal(f"More than one price list matches '{said}': {', '.join(names)}. Which one?",
                      "price_list_ambiguous", options=names, field="price_list",
                      choices=[{"label": n, "ref": n} for n in names])
    return None


def _want_list(ctx: Ctx, said: str) -> dict:
    """The list the name means, or the unknown-list refusal with the company's lists as its choices."""
    found = _find_list(ctx, said)
    if found is None:
        names = [r["name"] for r in _all_lists(ctx)]
        raise Refusal(f"I can't find a price list called '{said}'.", "price_list_unknown",
                      options=names, field="price_list", choices=[{"label": n, "ref": n} for n in names])
    return found


def list_rate(ctx: Ctx, customer_id: str, item_id: str) -> tuple[Decimal, str | None]:
    """The rate the customer pays for the item, with the list that prices it: the customer's price list rate
    with the list's name, else the item's standard rate with none."""
    link = ctx.conn.execute(select(t.customer_price).where(
        t.customer_price.c.company_id == ctx.company_id,
        t.customer_price.c.customer_id == customer_id)).mappings().first()
    if link is not None:
        row = ctx.conn.execute(select(t.item_price.c.rate, t.price_list.c.name).join(
            t.price_list, (t.price_list.c.company_id == t.item_price.c.company_id)
            & (t.price_list.c.id == t.item_price.c.price_list_id)).where(
            t.item_price.c.company_id == ctx.company_id,
            t.item_price.c.price_list_id == link["price_list_id"],
            t.item_price.c.item_id == item_id)).mappings().first()
        if row is not None:
            return to_decimal(row["rate"]), row["name"]
    item = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if item is None:
        raise Refusal(f"{ctx.company_name} has no such item.", "item_unknown", item=item_id)
    return to_decimal(item["standard_rate"]), None


def list_name_words(price_list: str, customer_name: str) -> str:
    """The card's words for a list that priced a line the person gave no rate for."""
    return f"{price_list}: {customer_name} is on the {price_list} price list."


def card_list_filled(sh: Shown, k: int, price_list: str | None, customer_name: str) -> None:
    """The one `filled` entry that names the list on a card (order, invoice, quote or repeating invoice): line
    `k` was priced by the customer's list. A line at the item's own rate names no list."""
    if price_list is not None:
        sh.filled(f"items.{k}.price_list", price_list, "customer_price_list",
                  list_name_words(price_list, customer_name))


def company_day(ctx: Ctx, stamp: dt.datetime) -> dt.date:
    """The calendar day of a stored moment in the company's time zone (a moment with no zone is UTC)."""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    zone = (ctx.extra or {}).get("time_zone")
    return stamp.astimezone(ZoneInfo(zone) if zone else dt.timezone.utc).date()


def changed_on(ctx: Ctx, customer_id: str, item_id: str, day: dt.date) -> dt.date | None:
    """The day the customer's list rate for the item was set, when that day is after `day`; else None. The
    books keep no old rates, so this is the only trace of a rate that moved after the document's date. A line
    at the item's own rate has none."""
    link = ctx.conn.execute(select(t.customer_price.c.price_list_id).where(
        t.customer_price.c.company_id == ctx.company_id,
        t.customer_price.c.customer_id == customer_id)).scalar_one_or_none()
    if link is None:
        return None
    stamp = ctx.conn.execute(select(t.item_price.c.updated_at).where(
        t.item_price.c.company_id == ctx.company_id, t.item_price.c.price_list_id == link,
        t.item_price.c.item_id == item_id)).scalar_one_or_none()
    if stamp is None:
        return None
    moved = company_day(ctx, stamp)
    return moved if moved > day else None


def price_change_words(sh: Shown, price_list: str, item_name: str, moved: dt.date, rate: Decimal) -> str:
    """The warning for a line that takes the price of today although the document is dated before the price
    changed. The rate is a figure of the card."""
    return (f"The {price_list} price of {item_name} changed on {moved:%d %b %Y}. The books use the price of "
            f"today, {sh.unit_price(rate)}. Say the price if it was different.")


def card_price_changes(sh: Shown, ctx: Ctx, customer_id: str, priced: list, day: dt.date | None) -> None:
    """One warning for each line priced by the customer's list whose rate was set after `day`. A document with
    no date the person gave has no day to be before, so it gets no warning."""
    if day is None:
        return
    for p in priced:
        if p.item is None or p.price_list is None:
            continue
        moved = changed_on(ctx, customer_id, p.item["id"], day)
        if moved is not None:
            sh.warning(price_change_words(sh, p.price_list, p.item["name"], moved, p.rate))


def keeps_its_price(ctx: Ctx, customer_id: str,
                    list_id: str | None) -> list[tuple[str, str, Decimal, str]]:
    """The repeating invoices of the customer that are not ended and hold a line whose stored rate differs from
    what the customer would pay at `list_id` (None: no list, the item's own rate): (number, item, stored rate,
    currency). A list holds rates in the books currency only and never prices a repeating invoice in another
    currency, so each line of such an invoice is named, whatever its rate."""
    from . import recurring as rec
    out: list[tuple[str, str, Decimal, str]] = []
    schedules = ctx.conn.execute(select(rec.recurring.c.id, rec.recurring.c.number,
                                        rec.recurring.c.currency).where(
        rec.recurring.c.company_id == ctx.company_id, rec.recurring.c.customer_id == customer_id,
        rec.recurring.c.state != "ended").order_by(rec.recurring.c.number)).mappings().all()
    for sched in schedules:
        foreign = sched["currency"] != ctx.currency
        for ln in rec.schedule_lines(ctx, sched["id"]):
            now_rate = None
            if list_id is not None:
                now_rate = ctx.conn.execute(select(t.item_price.c.rate).where(
                    t.item_price.c.company_id == ctx.company_id, t.item_price.c.price_list_id == list_id,
                    t.item_price.c.item_id == ln["item_id"])).scalar_one_or_none()
            item = ctx.conn.execute(select(m.item.c.name, m.item.c.standard_rate).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id == ln["item_id"])).mappings().first()
            if item is None:
                continue
            if now_rate is None:
                now_rate = item["standard_rate"]
            if foreign or to_decimal(now_rate) != to_decimal(ln["rate"]):
                out.append((sched["number"], item["name"], to_decimal(ln["rate"]), sched["currency"]))
    return out


def price_read_rows(ctx: Ctx, customer_id: str, item_ids: list[str]) -> list[tuple[str, str]]:
    """The price rows a card depends on: the customer's link, when it has one, and the link's rates for the
    items priced."""
    link = ctx.conn.execute(select(t.customer_price.c.id, t.customer_price.c.price_list_id).where(
        t.customer_price.c.company_id == ctx.company_id,
        t.customer_price.c.customer_id == customer_id)).mappings().first()
    if link is None:
        return []
    rows = [("sales_customer_price", link["id"])]
    if item_ids:
        rows += [("sales_item_price", pid) for pid in ctx.conn.execute(select(t.item_price.c.id).where(
            t.item_price.c.company_id == ctx.company_id,
            t.item_price.c.price_list_id == link["price_list_id"],
            t.item_price.c.item_id.in_(item_ids))).scalars()]
    return rows


# ---------- set_item_price ----------

class SetItemPrice(Input):
    """One rate on one price list: the owner's own list rate as exact decimal text. A name with no list makes
    the list."""
    price_list: str = Field(description="The price list's name, e.g. Wholesale; a name with no list makes it.",
                            min_length=1, max_length=140)
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    rate: Annotated[str, BeforeValidator(_rate_text)] = Field(
        description="The rate as exact decimal text, e.g. 25.00.")
    unit: str | None = Field(
        default=None, max_length=20, exclude_if=_not_named,
        description="The unit that the rate is for, as the owner said it, e.g. case. "
                    "Leave it out only when the owner named no unit.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a rate posts nothing, so it takes no date."""
        return True


@dataclass
class ItemPricePlan:
    """Everything setting a rate writes: the list as sent, the stored list (None when the card makes it), the
    item, the parsed rate with its stored spelling, and the stored rate row (None when the card adds it)."""
    name: str
    price_list: dict | None
    item: dict
    rate: Decimal
    spelling: str
    stored: dict | None
    said: LineUnits | None = None  # the price as said for one of another unit, when the owner named one


def _plan_item_price(ctx: Ctx, inp: SetItemPrice) -> ItemPricePlan:
    name = inp.price_list.strip()
    found = _find_list(ctx, name)
    item = find_item(ctx, inp.item)
    rate = _parse_rate(ctx, inp.rate)
    said = None
    per_unit = price_in_stock_units(ctx, item, rate, inp.unit, ctx.currency)
    if per_unit is not None:  # a list keeps the price of one stock unit: a case price is kept as that
        rate, said = per_unit
        if said.unit == item["unit"]:
            said = None
    stored = None
    if found is not None:
        row = ctx.conn.execute(select(t.item_price).where(
            t.item_price.c.company_id == ctx.company_id, t.item_price.c.price_list_id == found["id"],
            t.item_price.c.item_id == item["id"])).mappings().first()
        stored = None if row is None else dict(row)
    # the price of one stock unit worked out from a case price is written as the card writes a price: 3.20, not 3.2
    spelling = format(rate, "f") if per_unit is None else fmt_rate(rate, ctx.currency).replace(",", "")
    return ItemPricePlan(name, found, item, rate, spelling, stored, said)


def preview_item_price(ctx: Ctx, inp: SetItemPrice) -> Preview:
    plan = _plan_item_price(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Price list", plan.name)
    if plan.price_list is None:
        sh.line("New list", f"{plan.name} does not exist yet; approving this card makes it.")
    sh.line("Item", plan.item["name"])
    if plan.said is None:
        sh.line("Rate", f"{sh.unit_price(plan.rate)} {sh.currency}")
    else:
        sh.line("Rate", f"{sh.unit_price(plan.rate)} {sh.currency} per {plan.said.stock_unit} "
                        f"({sh.unit_price(plan.said.said_rate)} per {plan.said.unit})")
    if plan.stored is not None and to_decimal(plan.stored["rate"]) != plan.rate:
        sh.line("Was", f"{sh.unit_price(to_decimal(plan.stored['rate']))} {sh.currency}")
    sh.book("Nothing is posted.")
    sh.title(f"Set the {plan.name} rate of {plan.item['name']}")
    listed: tuple = ("new", plan.name) if plan.price_list is None else (plan.price_list["id"],)
    return Preview(sh.card(), state_token(ctx.company_id, *listed, plan.item["id"], plan.spelling,
                                     plan.stored["rate"] if plan.stored is not None else None,
                                     *([plan.said.unit, plan.said.said_rate] if plan.said is not None else [])))


def read_set_item_price(ctx: Ctx, inp: SetItemPrice) -> list[tuple[str, str]]:
    plan = _plan_item_price(ctx, inp)
    rows = [("company", ctx.company_id), ("item", plan.item["id"])]
    if plan.price_list is not None:
        rows.append(("sales_price_list", plan.price_list["id"]))
    if plan.stored is not None:
        rows.append(("sales_item_price", plan.stored["id"]))
    return rows


def _item_price_result(ctx: Ctx, price_list: str, item: str, spelling: str, said: LineUnits | None = None) -> Result:
    if said is None:
        return Result(f"Set the {price_list} rate of {item} to {spelling} {ctx.currency}.",
                      {"price_list": price_list, "item": item, "rate": spelling})
    return Result(f"Set the {price_list} rate of {item} to {spelling} {ctx.currency} per {said.stock_unit} "
                  f"({format(said.said_rate, 'f')} per {said.unit}).",
                  {"price_list": price_list, "item": item, "rate": spelling})


def commit_item_price(ctx: Ctx, inp: SetItemPrice, key: str) -> Result:
    plan = _plan_item_price(ctx, inp)
    if plan.price_list is None:
        lid = new_id()
        ctx.conn.execute(t.price_list.insert().values(
            id=lid, company_id=ctx.company_id, name=plan.name, currency=ctx.currency, created_at=now()))
        audit(ctx, "set_item_price", "sales_price_list", lid, detail={"name": plan.name})
    else:
        lid = plan.price_list["id"]
    if plan.stored is None:
        pid = new_id()
        ctx.conn.execute(t.item_price.insert().values(
            id=pid, company_id=ctx.company_id, price_list_id=lid, item_id=plan.item["id"],
            rate=plan.rate, updated_at=now()))
        audit(ctx, "set_item_price", "sales_item_price", pid,
              detail={"price_list": plan.name, "item": plan.item["name"], "rate": plan.spelling})
    else:
        ctx.conn.execute(t.item_price.update().where(
            t.item_price.c.company_id == ctx.company_id, t.item_price.c.id == plan.stored["id"]).values(
            rate=plan.rate, updated_at=now()))
        audit(ctx, "set_item_price", "sales_item_price", plan.stored["id"],
              detail={"price_list": plan.name, "item": plan.item["name"], "rate": plan.spelling})
    return _item_price_result(ctx, plan.name, plan.item["name"], plan.spelling, plan.said)


def item_price_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed rate by its operation key, from its outcome row (price rows carry no key)."""
    return committed_result(ctx, key, contract="set_item_price")


SET_ITEM_PRICE = WriteContract(
    "set_item_price", "sales", "write",
    "Set one rate on one price list, making the list when the owner names a new one.",
    SetItemPrice, preview=preview_item_price, commit=commit_item_price,
    find_by_operation_key=item_price_by_key, read_set=read_set_item_price, amounts=(),
    moves_money=False, policy_class="routine", no_date_reason={"en": "Setting a price list rate posts nothing."})


# ---------- set_customer_price_list ----------

class SetCustomerPriceList(Input):
    """The price list a customer buys at: link the customer to a list, or clear the link."""
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    price_list: str | None = Field(
        default=None, max_length=140, description="The price list's name; left out with clear.")
    clear: bool = Field(default=False, exclude_if=_not_named,
                        description="True to remove the customer's link; left out otherwise.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a customer's list posts nothing, so it takes no date."""
        return True


@dataclass
class CustomerPricePlan:
    """Everything setting a customer's list writes: the customer, whether the card clears, the stored list and
    the sent name on the link path, and the stored link with its list's name (either None when none)."""
    customer: dict
    clear: bool
    price_list: dict | None
    name: str | None
    stored: dict | None
    old_name: str | None


def _plan_customer_price(ctx: Ctx, inp: SetCustomerPriceList) -> CustomerPricePlan:
    cust = find_customer(ctx, inp.customer)
    if inp.clear and inp.price_list is not None:
        raise Refusal("Give either price_list or clear, not both.", "clear_both")
    stored = None
    row = ctx.conn.execute(select(t.customer_price).where(
        t.customer_price.c.company_id == ctx.company_id,
        t.customer_price.c.customer_id == cust["id"])).mappings().first()
    if row is not None:
        stored = dict(row)
    old_name = None
    if stored is not None:
        old_name = ctx.conn.execute(select(t.price_list.c.name).where(
            t.price_list.c.company_id == ctx.company_id,
            t.price_list.c.id == stored["price_list_id"])).scalar_one()
    if inp.clear:
        if stored is None:
            raise Refusal(f"{cust['name']} has no price list; nothing would change.", "nothing_to_change")
        return CustomerPricePlan(cust, True, None, None, stored, old_name)
    if inp.price_list is None or not inp.price_list.strip():
        raise Refusal("Name a price list, or pass clear to remove the link.", "price_list_missing")
    found = _want_list(ctx, inp.price_list.strip())
    return CustomerPricePlan(cust, False, found, found["name"], stored, old_name)


def preview_customer_price(ctx: Ctx, inp: SetCustomerPriceList) -> Preview:
    plan = _plan_customer_price(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, plan.customer))
    if plan.clear:
        sh.line("Price list", plan.old_name or "")
        sh.line("Link", "removed")
        title = f"Clear the price list of {plan.customer['name']}"
    else:
        sh.line("Price list", plan.name or "")
        if plan.old_name is not None and plan.old_name != plan.name:
            sh.line("Was", plan.old_name)
        title = f"Set the price list of {plan.customer['name']}"
    for number, item_name, stored, currency in keeps_its_price(
            ctx, plan.customer["id"], plan.price_list["id"] if plan.price_list is not None else None):
        books_currency, sh.currency = sh.currency, currency
        try:
            rate = sh.unit_price(stored) + ("" if currency == books_currency else f" {currency}")
            sh.line("Keeps its price", f"{number}: {item_name} at {rate}; a repeating invoice "
                                       "keeps the rates it stored")
        finally:
            sh.currency = books_currency
    sh.book("Nothing is posted.")
    sh.title(title)
    return Preview(sh.card(), state_token(ctx.company_id, plan.customer["id"], plan.clear,
                                     plan.price_list["id"] if plan.price_list is not None else None,
                                     plan.stored["id"] if plan.stored is not None else None))


def read_set_customer_price(ctx: Ctx, inp: SetCustomerPriceList) -> list[tuple[str, str]]:
    plan = _plan_customer_price(ctx, inp)
    rows = [("company", ctx.company_id), ("party", plan.customer["id"])]
    if plan.stored is not None:
        rows.append(("sales_customer_price", plan.stored["id"]))
    if plan.price_list is not None:
        rows.append(("sales_price_list", plan.price_list["id"]))
    return rows


def commit_customer_price(ctx: Ctx, inp: SetCustomerPriceList, key: str) -> Result:
    plan = _plan_customer_price(ctx, inp)
    name = plan.customer["name"]
    if plan.clear:
        assert plan.stored is not None and plan.old_name is not None
        ctx.conn.execute(t.customer_price.delete().where(
            t.customer_price.c.company_id == ctx.company_id,
            t.customer_price.c.id == plan.stored["id"]))
        audit(ctx, "set_customer_price_list", "sales_customer_price", plan.stored["id"],
              detail={"customer": name, "cleared": plan.old_name})
        return Result(f"Cleared the price list of {name} (was {plan.old_name}).",
                      {"customer": name, "price_list": None})
    assert plan.price_list is not None and plan.name is not None
    if plan.stored is None:
        cid = new_id()
        ctx.conn.execute(t.customer_price.insert().values(
            id=cid, company_id=ctx.company_id, customer_id=plan.customer["id"],
            price_list_id=plan.price_list["id"]))
        audit(ctx, "set_customer_price_list", "sales_customer_price", cid,
              detail={"customer": name, "price_list": plan.name})
    else:
        ctx.conn.execute(t.customer_price.update().where(
            t.customer_price.c.company_id == ctx.company_id,
            t.customer_price.c.id == plan.stored["id"]).values(price_list_id=plan.price_list["id"]))
        audit(ctx, "set_customer_price_list", "sales_customer_price", plan.stored["id"],
              detail={"customer": name, "price_list": plan.name})
    return Result(f"Set the price list of {name} to {plan.name}.",
                  {"customer": name, "price_list": plan.name})


def customer_price_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed link by its operation key, from its outcome row (link rows carry no key)."""
    return committed_result(ctx, key, contract="set_customer_price_list")


SET_CUSTOMER_PRICE_LIST = WriteContract(
    "set_customer_price_list", "sales", "write",
    "Link a customer to a price list, or clear the link.",
    SetCustomerPriceList, preview=preview_customer_price, commit=commit_customer_price,
    find_by_operation_key=customer_price_by_key, read_set=read_set_customer_price, amounts=(),
    moves_money=False, policy_class="routine", no_date_reason={"en": "Setting a customer's price list posts nothing."})


# ---------- list_item_prices ----------

class ListItemPrices(Input):
    price_list: str | None = Field(default=None, max_length=200,
                                   description="A price list's name, to show only its rates.")
    item: str | None = Field(default=None, max_length=200,
                             description="An item's name, to show only its rates.")


def list_item_prices(ctx: Ctx, inp: ListItemPrices) -> Result:
    q = select(t.price_list.c.name.label("list_name"), m.item.c.name.label("item_name"),
               t.item_price.c.rate).join(
        t.price_list, (t.price_list.c.company_id == t.item_price.c.company_id)
        & (t.price_list.c.id == t.item_price.c.price_list_id)).join(
        m.item, (m.item.c.company_id == t.item_price.c.company_id)
        & (m.item.c.id == t.item_price.c.item_id)).where(
        t.item_price.c.company_id == ctx.company_id).order_by(
        t.price_list.c.name, m.item.c.name)
    if inp.price_list is not None:
        if not inp.price_list:
            raise Refusal("Which price list?", "price_list_missing")
        q = q.where(t.item_price.c.price_list_id == _want_list(ctx, inp.price_list)["id"])
    if inp.item is not None:
        q = q.where(t.item_price.c.item_id == find_item(ctx, inp.item)["id"])
    rows = [dict(r) for r in ctx.conn.execute(q).mappings()]
    if not rows:
        return Result("Item prices: none.", {"count": 0, "rows": []})
    sh = Shown(ctx.currency)
    lines = [f"Item prices: {len(rows)}."]
    data = []
    for row in rows:
        shown = sh.unit_price(to_decimal(row["rate"]), "rate", f"{row['list_name']}:{row['item_name']}")
        lines.append(f"  {row['list_name']} {row['item_name']} {shown}")
        data.append({"price_list": row["list_name"], "item": row["item_name"],
                     "rate": format(to_decimal(row["rate"]), "f")})
    return Result("\n".join(lines), {"count": len(rows), "rows": data}, [], sh.amounts)


LIST_ITEM_PRICES = Contract(
    "list_item_prices", "sales", "read",
    "List price list rates per list and item, with filters for one list or one item.",
    ListItemPrices, run=list_item_prices, amounts=("rate",))

CONTRACTS = [SET_ITEM_PRICE, SET_CUSTOMER_PRICE_LIST, LIST_ITEM_PRICES]

DECLARES = {"tool_areas": {"set_item_price": ToolPlace(area="quotes_orders", place=140),
                           "set_customer_price_list": ToolPlace(area="customers_items", place=50),
                           "list_item_prices": ToolPlace(area="quotes_orders", place=150)}}


# ---------- the read other apps ask: sales.list_prices ----------

class ListPricesIn(ServiceModel):
    """The prices a customer pays for items: by ids, as another app holds them."""
    customer_id: str
    item_ids: list[str]


class ListPriceRow(ServiceModel):
    item_id: str
    rate: str  # exact decimal text, up to four places
    price_list: str | None = None  # the list that prices it; none for the item's own rate


class ListPricesOut(ServiceModel):
    rows: list[ListPriceRow]
    read_rows: list[list[str]]  # the price rows a card that uses these rates depends on


def list_prices_fn(ctx: Ctx, inp: ListPricesIn) -> dict:
    """Each item at the customer's list rate, else at its own rate: the answer of `list_rate`, one row for each
    item asked, in the order asked, with the price rows a card must read."""
    rows = []
    for item_id in inp.item_ids:
        rate, name = list_rate(ctx, inp.customer_id, item_id)
        rows.append({"item_id": item_id, "rate": format(rate, "f"), "price_list": name})
    return {"rows": rows, "read_rows": [list(r) for r in price_read_rows(ctx, inp.customer_id, inp.item_ids)]}


SERVICES = [Service("list_prices", "read", ListPricesIn, ListPricesOut, list_prices_fn)]
