"""The tax an item holds for sales or for purchases, and the normal tax of the books for sales (tax_0007).

A row of `tax_item` holds a list of pairs: a held tax and the other form of the same tax ("in the price" or "on
top"), or no other form. The empty list means "no tax". An item with no row holds nothing. A row with no item is
the normal tax of the books. `set_item_tax` is the one writer; it always asks. This module also answers what the
other parts read: the pairs of an item, the items that hold no tax yet, and who holds a tax.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Callable, Literal

from pydantic import Field, model_validator
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token
from erpclaw_core.masters import find_item, match, match_noted
from erpclaw_core.money import fmt, fmt_rate, quantize, to_decimal
from erpclaw_core.plugins import call_service, is_enabled, pack_for_country

from . import rates
from . import tables_rates as t
from .compute import _excluded, _included, in_price_order

SIDE = "sale"
PURCHASE = "purchase"
SHOWN_ITEMS = 8  # item lines on a card, then "and N more"
NAMED_ITEMS = 5  # items named in a sentence of the answer, then "and N more"
SHOWN_SCHEDULES = 10
IN_PRICE, ON_TOP = "in the price", "on top"


# ---------- what is stored ----------

def pairs_of(raw: str | None) -> list[tuple[str, str]]:
    """The pairs of a stored row: (held tax id, id of the other form or "")."""
    out = []
    for held in json.loads(raw) if raw else []:
        out.append((held[0], held[1] if len(held) > 1 else ""))
    return out


def _dump(pairs: list[tuple[str, str]]) -> str:
    return json.dumps([[held, other] for held, other in pairs])


def rows_by_item(ctx: Ctx, side: str = SIDE) -> dict[str | None, dict]:
    """Every row of the company for a side (sales unless said) by its item id; the key None is the normal tax of
    the books."""
    return {r["item_id"]: dict(r) for r in ctx.conn.execute(select(t.tax_item).where(
        t.tax_item.c.company_id == ctx.company_id, t.tax_item.c.side == side)).mappings()}


def held_pairs(ctx: Ctx, item_id: str | None) -> list[tuple[str, str]] | None:
    """What an item holds for sales: None when it holds nothing, the empty list for "no tax", else its pairs. The
    item None is the normal tax of the books."""
    row = ctx.conn.execute(select(t.tax_item.c.taxes).where(
        t.tax_item.c.company_id == ctx.company_id, t.tax_item.c.side == SIDE,
        (t.tax_item.c.item_id == item_id) if item_id is not None else t.tax_item.c.item_id.is_(None))).first()
    return None if row is None else pairs_of(row[0])


def items_without_tax(ctx: Ctx, side: str = SIDE) -> list[dict]:
    """The items that hold nothing for a side yet (an item that is discontinued is left out), by name."""
    held = {r["item_id"] for r in rows_by_item(ctx, side).values() if r["item_id"] is not None}
    return [dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.status != "discontinued").order_by(m.item.c.name)).mappings()
        if r["id"] not in held]


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def without_words(n: int) -> str:
    """The hint: how many items have no tax of their own, and the action that sets them."""
    if n == 1:
        return ("1 item has no tax of its own, so a sale takes the tax of the till. "
                "Set it with set_item_tax.")
    return f"{n} items have no tax of their own, so a sale takes the tax of the till. Set them with set_item_tax."


def hint_words(ctx: Ctx) -> str:
    """The hint of add_tax_rate, set_up_till and change_till: empty when every item holds a tax."""
    n = len(items_without_tax(ctx))
    return without_words(n) if n else ""


def sale_taxes_live(ctx: Ctx) -> int:
    """How many taxes for sales are on."""
    return sum(1 for v in rates._latest_versions(rates._company_rates(ctx))
               if v["active"] and v["kind"] in ("sale", "both"))


def holders(ctx: Ctx, sides: tuple[str, ...] = (SIDE, PURCHASE)) -> dict[str, set[str | None]]:
    """For each tax name (case folded), the items that hold it as a held tax or as its other form, on these sides
    (sales and purchases by default); None in the set stands for the normal tax of the books."""
    names = {r["id"]: r["name"].casefold() for r in rates._company_rates(ctx)}
    out: dict[str, set[str | None]] = {}
    for side in sides:
        for item_id, row in rows_by_item(ctx, side).items():
            for held, other in pairs_of(row["taxes"]):
                for tax_id in (held, other):
                    if tax_id in names:
                        out.setdefault(names[tax_id], set()).add(item_id)
    return out


def known_partners(ctx: Ctx) -> dict[str, str]:
    """Each tax name (case folded) that is a pair in the books, with the name of its other form (case folded)."""
    names = {r["id"]: r["name"].casefold() for r in rates._company_rates(ctx)}
    out: dict[str, str] = {}
    for row in rows_by_item(ctx).values():
        for held, other in pairs_of(row["taxes"]):
            if held in names and other in names:
                out[names[held]], out[names[other]] = names[other], names[held]
    return out


# ---------- the input ----------

class TaxChoice(Input):
    tax: str = Field(min_length=1, max_length=60, description="The tax name as the owner said it.")
    other_form: str | None = Field(
        default=None, min_length=1, max_length=60,
        description="Only when this tax has another form of the same tax (in the price, or on top) that the books "
                    "do not pair yet: the name of that other form. A pair the books know is kept as it is.")


class SetItemTax(Input):
    items: list[str] = Field(default_factory=list, max_length=100,
                             description="The items by name, as the owner said them.")
    all_without_tax: bool = Field(default=False, description="true: every item that holds no tax yet.")
    normal_tax: bool = Field(default=False, description="true: the normal tax of these books instead of items.")
    taxes: list[TaxChoice] = Field(default_factory=list, max_length=5,
                                   description="The taxes that the items, or the books, hold for sales.")
    no_tax: bool = Field(default=False, description="true: they hold no tax, and that is on purpose.")
    clear: bool = Field(default=False, description="true: they hold nothing again.")
    price_includes_tax: bool | None = Field(
        default=None, description="Only for a tax with two forms: true if the item prices of the owner have "
                                  "the tax in them, false if the tax comes on top. Say it only when the owner did.")
    side: Literal["sale", "purchase"] = Field(
        default="sale", description="purchase: the tax that the items hold on a purchase order, a tax for "
                                    "purchases with one form only; never in US books. Else sales.")

    @model_validator(mode="after")
    def _one_target_one_word(self):
        targets = [bool(self.items), self.all_without_tax, self.normal_tax]
        if sum(targets) != 1:
            raise ValueError("name the items, or all_without_tax, or normal_tax: one of them")
        if self.side == PURCHASE and self.normal_tax:
            raise ValueError("purchases have no normal tax: name the items, or all_without_tax")
        if sum([bool(self.taxes), self.no_tax, self.clear]) != 1:
            raise ValueError("name the taxes, or no_tax, or clear: one of them")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Storing the tax of an item posts nothing, so it takes no business date."""
        return True


# ---------- the plan ----------

@dataclass
class Pair:
    held: dict                     # the version of the held tax in force today
    other: dict | None = None      # the version of the other form, when there is one
    asked: bool = False            # the held form was taken from what was named, nothing decided it
    fresh: bool = False            # the books did not know the pair: the owner named it


@dataclass
class Plan:
    targets: list[dict | None]     # items, or [None] for the normal tax
    mode: Literal["set", "none", "clear"]
    pairs: list[Pair]
    rows: dict
    warnings: list[str] = field(default_factory=list)
    changed: list[dict | None] = field(default_factory=list)
    new_pairs: list[tuple[str, str]] = field(default_factory=list)
    new_normal_needed: bool = False
    by_id: dict = field(default_factory=dict)
    versions: dict = field(default_factory=dict)   # name (case folded) -> versions, oldest first
    side: str = SIDE


def _by_name(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in sorted(rows, key=rates._start_key):
        out.setdefault(row["name"].casefold(), []).append(row)
    return out


def _on(versions: list[dict], day: date) -> dict:
    """The version in force on a day: the last that has started, else the first."""
    chosen = None
    for v in versions:
        if v["start_date"] is None or v["start_date"] <= day:
            chosen = v
    return chosen or versions[0]


def _usable(plan_versions: dict, row: dict, day: date, side: str = SIDE) -> dict:
    """The version of a held tax in force today, or a refusal that names the tax."""
    versions = plan_versions[row["name"].casefold()]
    latest = versions[-1]
    if side == PURCHASE and latest["kind"] == "sale":
        raise Refusal(f"{latest['name']} is a tax for sales. Purchases hold a tax for purchases.", "item_tax_kind")
    if side == SIDE and latest["kind"] == "purchase":
        raise Refusal(f"{latest['name']} is a tax for purchases. Sales hold a tax for sales.", "item_tax_kind")
    if not latest["active"]:
        raise Refusal(f"{latest['name']} is switched off. Name another tax.", "item_tax_off")
    if latest["end_date"] is not None and latest["end_date"] < day:
        raise Refusal(f"{latest['name']} ended on {latest['end_date']:%d %b %Y}. Name another tax.",
                      "item_tax_ended")
    return _on(versions, day)


def _is_percent(v: dict) -> bool:
    return v["type"] == "percent" and Decimal(v["rate"]) > 0


def _till_names(ctx: Ctx) -> set[str]:
    """The taxes the tills hold as their default (case folded); none when the point-of-sale app is off."""
    try:
        return {n.casefold() for n in call_service(ctx, "tax", "pos.till_taxes", {})["names"]}
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return set()


def _plan(ctx: Ctx, inp: SetItemTax) -> Plan:
    day = ctx.today
    side = inp.side
    if side == PURCHASE and us_books(ctx):
        raise Refusal("In US books the tax on a bill is part of the cost, so items hold no tax for purchases.",
                      "item_tax_us_purchase")
    all_rates = rates._company_rates(ctx)
    versions = _by_name(all_rates)
    by_id = {r["id"]: r for r in all_rates}
    rows = rows_by_item(ctx, side)
    if inp.normal_tax:
        targets: list[dict | None] = [None]
    elif inp.all_without_tax:
        targets = items_without_tax(ctx, side)
        if not targets:
            raise Refusal("Every item holds a tax already, so nothing was changed.", "item_tax_none_left")
    else:
        targets, seen = [], set()
        for said in inp.items:
            item = find_item(ctx, said)
            if item["id"] not in seen:
                seen.add(item["id"])
                targets.append(item)
    latest = rates._latest_versions(all_rates)
    plan = Plan(targets, "clear" if inp.clear else "none" if inp.no_tax else "set", [], rows,
                by_id=by_id, versions=versions, side=side)
    if plan.mode == "set":
        (_plan_purchase if side == PURCHASE else _plan_pairs)(ctx, inp, plan, latest, day)
    pairs = _stored(plan)
    plan.new_pairs = pairs
    for target in targets:
        key = None if target is None else target["id"]
        row = rows.get(key)
        if plan.mode == "clear":
            if row is not None:
                plan.changed.append(target)
        elif row is None or _names(plan, pairs_of(row["taxes"])) != _names(plan, pairs):
            plan.changed.append(target)
    if not plan.changed:
        raise Refusal("Nothing to change: " + ("these hold no tax already." if plan.mode == "clear"
                                                 else "they hold this already."), "item_tax_same")
    books_row = rows.get(None)
    plan.new_normal_needed = (not inp.normal_tax and books_row is None
                              and any(p.other is not None for p in plan.pairs))
    return plan


def us_books(ctx: Ctx) -> bool:
    """Whether the books run on the US pack: there the tax on a bill is part of its cost."""
    pack = pack_for_country("US")
    return pack is not None and is_enabled(ctx.conn, pack)


def _plan_purchase(ctx: Ctx, inp: SetItemTax, plan: Plan, latest: list[dict], day: date) -> None:
    """The taxes an item holds for purchases: taxes for purchases, each with one form. A question between near
    names is answered by the taxes that fit a purchase, as on a bill."""
    fitting = [v for v in latest if v["kind"] in ("purchase", "both")]
    seen: set[str] = set()
    for choice in inp.taxes:
        try:
            named = match_noted(ctx, latest, choice.tax, "tax")
        except Refusal as refused:
            if not refused.code.endswith("_ambiguous") or not fitting:
                raise
            try:
                named = match_noted(ctx, fitting, choice.tax, "tax")
            except Refusal:
                raise refused from None
        if named["name"].casefold() in seen:
            raise Refusal(f"{named['name']} is named twice.", "item_tax_twice")
        seen.add(named["name"].casefold())
        held = _usable(plan.versions, named, day, PURCHASE)
        if choice.other_form is not None:
            plan.warnings.append(f"A tax for purchases has one form only, so {choice.other_form} is left out.")
        plan.pairs.append(Pair(held))


def _names(plan: Plan, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Pairs by tax name: a new version of a rate has another id, and the same tax is still the same."""
    def name(tax_id: str) -> str:
        return plan.by_id[tax_id]["name"].casefold() if tax_id in plan.by_id else tax_id
    return [(name(held), name(other) if other else "") for held, other in pairs]


def _stored(plan: Plan) -> list[tuple[str, str]]:
    if plan.mode != "set":
        return []
    return [(p.held["id"], p.other["id"] if p.other is not None else "") for p in plan.pairs]


def _plan_pairs(ctx: Ctx, inp: SetItemTax, plan: Plan, latest: list[dict], day: date) -> None:
    known = known_partners(ctx)
    till = _till_names(ctx) if not inp.normal_tax else set()
    seen: set[str] = set()
    for choice in inp.taxes:
        named = match_noted(ctx, latest, choice.tax, "tax")
        if named["name"].casefold() in seen:
            raise Refusal(f"{named['name']} is named twice.", "item_tax_twice")
        seen.add(named["name"].casefold())
        held = _usable(plan.versions, named, day)
        if inp.normal_tax:
            if choice.other_form is not None:
                plan.warnings.append(f"The normal tax takes no other form, so {choice.other_form} is left out.")
            plan.pairs.append(Pair(held))
            continue
        partner_name = known.get(held["name"].casefold())
        other = None
        if not _is_percent(held):
            if choice.other_form is not None:
                plan.warnings.append(f"{held['name']} has no other form, so {choice.other_form} is left out.")
        elif partner_name is not None:
            other = _usable(plan.versions, plan.versions[partner_name][-1], day)
            if choice.other_form is not None and match(latest, choice.other_form, "tax")["name"].casefold() \
                    != partner_name:
                plan.warnings.append(f"{held['name']} is paired with {other['name']} in these books. "
                                     f"That pair is kept, and {choice.other_form} is left out.")
        elif choice.other_form is not None:
            other_named = match_noted(ctx, latest, choice.other_form, "tax")
            other = _usable(plan.versions, other_named, day)
            if other["name"].casefold() == held["name"].casefold():
                raise Refusal(f"{held['name']} cannot be its own other form.", "item_tax_pair")
            if not _is_percent(other) or bool(other["price_included"]) == bool(held["price_included"]):
                raise Refusal(f"{other['name']} is not the other form of {held['name']}: one has the tax in the "
                              "price, the other has it on top, and both are percent taxes.", "item_tax_pair")
            if other["name"].casefold() in known:
                raise Refusal(f"{other['name']} is paired with {plan.versions[known[other['name'].casefold()]][-1]['name']} "
                              "already.", "item_tax_pair")
        pair = Pair(held, other, fresh=other is not None and partner_name is None)
        if other is not None:
            decided = _decide(inp, pair, till)
            if decided is None:
                pair.asked = True
            else:
                pair.held, pair.other = decided
            if other["rate"] != held["rate"]:
                plan.warnings.append(f"{other['name']} is {other['rate']}% and {held['name']} is {held['rate']}% "
                                     "today. Correct the old one with change_tax_rate.")
        plan.pairs.append(pair)


def _decide(inp: SetItemTax, pair: Pair, till: set[str]) -> tuple[dict, dict] | None:
    """The held form of a pair: the form that a till holds, else the form that matches what the owner said about
    the prices; None when nothing decides it."""
    a, b = pair.held, pair.other
    on_till = [v for v in (a, b) if v["name"].casefold() in till]
    if len(on_till) == 1:
        held = on_till[0]
    elif inp.price_includes_tax is not None:
        held = a if bool(a["price_included"]) == inp.price_includes_tax else b
    else:
        return None
    return (held, b if held is a else a)


# ---------- words ----------

def _form(v: dict) -> str:
    return IN_PRICE if v["price_included"] else ON_TOP


def _was(plan: Plan, row: dict | None) -> str:
    if row is None:
        return "nothing"
    pairs = pairs_of(row["taxes"])
    if not pairs:
        return "no tax"
    return " and ".join(plan.by_id[h]["name"] if h in plan.by_id else "a tax that is gone" for h, _ in pairs)


def _is_now(ctx: Ctx, plan: Plan, item: dict | None, sh: Shown, answer: bool, of: str) -> str:
    """What a target holds after the change: "to VAT 20% in the price (2.40 in 14.40). On top: VAT 20% on top.".
    In an answer the figures are named."""
    if plan.mode == "clear":
        return "to nothing"
    if plan.mode == "none":
        return "to no tax"
    parts = []
    inside: dict[str, Decimal] = {}
    if item is not None and plan.side == SIDE:
        # the engine's own rule for taxes in a price, for every in-price tax the item holds, for one unit
        in_price = in_price_order([p.held for p in plan.pairs])
        _, inside = _included(quantize(to_decimal(item["standard_rate"]), ctx.currency), Decimal(1), in_price,
                              ctx.currency)
    for pair in plan.pairs:
        text = pair.held["name"]
        if item is not None and plan.side == SIDE and pair.held["price_included"] and _is_percent(pair.held):
            price = to_decimal(item["standard_rate"])
            text += (f" ({sh.amount(inside[pair.held['id']], 'tax_in_price' if answer else None, of)} in "
                     f"{sh.unit_price(price, 'own_price' if answer else None, of)})")
        if pair.other is not None:
            text += f". {'On top' if pair.other['price_included'] is False else 'In the price'}: {pair.other['name']}"
        parts.append(text)
    return "to " + "; ".join(parts)


def _repeating(ctx: Ctx, plan: Plan) -> list[str]:
    """The repeating invoices that keep another tax, or none, than the one that the items now hold."""
    if plan.mode == "clear" or plan.targets == [None] or plan.side == PURCHASE:
        return []
    ids = [i["id"] for i in plan.changed if i is not None]
    try:
        found = call_service(ctx, "tax", "sales.recurring_taxes", {"item_ids": ids})["rows"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return []
    now = set()
    for pair in plan.pairs:
        now.add(pair.held["name"].casefold())
        if pair.other is not None:
            now.add(pair.other["name"].casefold())
    out, seen = [], set()
    for row in found:
        kept = {n.casefold() for n in row["taxes"]}
        same = not kept if plan.mode == "none" else bool(kept) and kept <= now
        if same:
            continue
        who = f"{row['number']} ({row['customer']}) keeps " + (", ".join(sorted(set(row["taxes"]))) or "no tax")
        if who not in seen:
            seen.add(who)
            out.append(f"{who}. Change it with change_recurring_invoice.")
    return out


Words = Callable[[Shown, bool], str]


def _new_pairs(plan: Plan) -> list[str]:
    """The pairs that the books did not know, each as "Low in and Low on", once."""
    out: list[str] = []
    for pair in plan.pairs:
        if pair.fresh and pair.other is not None:
            words = f"{pair.held['name']} and {pair.other['name']}"
            if words not in out:
                out.append(words)
    return out


def _words(ctx: Ctx, plan: Plan) -> tuple[list[tuple[str, Words]], list[Words]]:
    """The item sentences as (label, how to say the rest) and the warnings, each a function that records its own
    figures in a `Shown` just before the string that holds them is shown, named when it is for an answer."""
    items: list[tuple[str, Words]] = []
    for target in plan.changed:
        key = None if target is None else target["id"]
        label = "The normal tax of these books" if target is None else target["name"]
        was = _was(plan, plan.rows.get(key))

        def rest(sh: Shown, answer: bool, target=target, label=label, was=was) -> str:
            return f"from {was} {_is_now(ctx, plan, target, sh, answer, label)}."

        items.append((label, rest))
    warns: list[Words] = []
    asked = [p for p in plan.pairs if p.asked]
    if asked and plan.changed and plan.changed[0] is not None:
        first, name = plan.changed[0], asked[0].held["name"]

        def question(sh: Shown, answer: bool) -> str:
            price = sh.unit_price(to_decimal(first["standard_rate"]), "own_price" if answer else None, first["name"])
            return f"Is the {name} in the price {price}?"

        warns.append(question)
    warns += [lambda sh, answer, w=w: w for w in plan.warnings]
    changed_ids = {x["id"] for x in plan.changed if x is not None}
    left = [i for i in items_without_tax(ctx, plan.side) if i["id"] not in changed_ids]
    rest_n = len(left) + (len(changed_ids) if plan.mode == "clear" else 0)
    if rest_n:
        kind = "no tax yet" if plan.side == SIDE else "no purchase tax yet"
        warns.append(lambda sh, answer: f"{rest_n} {_plural(rest_n, 'item has', 'items have')} {kind}.")
    if plan.new_normal_needed:
        warns.append(lambda sh, answer: "These books have no normal tax. Which tax do sales have as a rule?")
    schedules = _repeating(ctx, plan)
    warns += [lambda sh, answer, w=w: w for w in schedules[:SHOWN_SCHEDULES]]
    if len(schedules) > SHOWN_SCHEDULES:
        more = len(schedules) - SHOWN_SCHEDULES
        warns.append(lambda sh, answer: f"{more} more repeating "
                                        f"{_plural(more, 'invoice keeps', 'invoices keep')} another tax or none.")
    return items, warns


# ---------- the contract ----------

def preview_set_item_tax(ctx: Ctx, inp: SetItemTax) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    items, warns = _words(ctx, plan)
    sh.title("Set the purchase tax of items" if plan.side == PURCHASE else
             "Set the tax of items" if plan.targets != [None] else "Set the normal tax of the books")
    for label, rest in items[:SHOWN_ITEMS]:
        sh.line(label, rest(sh, False))
    if len(items) > SHOWN_ITEMS:
        sh.line("More items", f"and {len(items) - SHOWN_ITEMS} more")
    for words in _new_pairs(plan):
        sh.line("New pair", words)
    for words in warns:
        sh.warning(words(sh, False))
    sh.book("Nothing posts to the books. " + (
        "A purchase order reads this tax from now on; posted documents keep theirs." if plan.side == PURCHASE else
        "A sale reads this tax from now on; posted documents keep theirs."))
    return Preview(sh.card(), state_token("item_tax", plan.mode, plan.side, *[x["id"] if x else "books" for x in plan.changed],
                                          *[(p.held["id"], p.other["id"] if p.other else "", p.asked)
                                            for p in plan.pairs],
                                          *[plan.rows.get(None if x is None else x["id"], {}).get("taxes")
                                            for x in plan.changed]))


def commit_set_item_tax(ctx: Ctx, inp: SetItemTax, key: str) -> Result:
    plan = _plan(ctx, inp)
    for target in plan.changed:
        item_id = None if target is None else target["id"]
        row = plan.rows.get(item_id)
        if plan.mode == "clear":
            ctx.conn.execute(t.tax_item.delete().where(
                t.tax_item.c.company_id == ctx.company_id, t.tax_item.c.id == row["id"]))
            rid = row["id"]
        elif row is None:
            rid = new_id()
            ctx.conn.execute(t.tax_item.insert().values(
                id=rid, company_id=ctx.company_id, item_id=item_id, side=plan.side, taxes=_dump(plan.new_pairs),
                set_on=ctx.today))
        else:
            rid = row["id"]
            ctx.conn.execute(t.tax_item.update().where(
                t.tax_item.c.company_id == ctx.company_id, t.tax_item.c.id == rid).values(
                taxes=_dump(plan.new_pairs), set_on=ctx.today))
        audit(ctx, "set_item_tax", "tax_item", rid, detail={
            "item": None if target is None else target["name"], "mode": plan.mode, "side": plan.side,
            "taxes": [[plan.by_id[h]["name"], plan.by_id[o]["name"] if o else None] for h, o in plan.new_pairs]})
    sh = Shown(ctx.currency)
    items, warns = _words(ctx, plan)
    head = "Set the normal tax of the books." if plan.targets == [None] else \
        f"Set the {'purchase ' if plan.side == PURCHASE else ''}tax of {len(plan.changed)} "\
        f"{_plural(len(plan.changed), 'item', 'items')}."
    parts = [head]
    for label, rest in items[:NAMED_ITEMS]:
        parts.append(f"{label}: {rest(sh, True)}")
    if len(items) > NAMED_ITEMS:
        parts.append(f"and {len(items) - NAMED_ITEMS} more.")
    parts += [f"New pair: {words}." for words in _new_pairs(plan)]
    parts += [words(sh, True) for words in warns]
    return Result(" ".join(parts), {"changed": len(plan.changed), "mode": plan.mode},
                  [fmt(to_decimal(a.value), ctx.currency) for a in sh.amounts], list(sh.amounts))


def read_set_set_item_tax(ctx: Ctx, inp: SetItemTax) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    out = [("company", ctx.company_id)]
    out += [("item", x["id"]) for x in plan.changed if x is not None]
    out += [("tax_item", plan.rows[None if x is None else x["id"]]["id"]) for x in plan.changed
            if plan.rows.get(None if x is None else x["id"]) is not None]
    for pair in plan.pairs:
        for v in plan.versions[pair.held["name"].casefold()]:
            out.append(("tax_rate", v["id"]))
        if pair.other is not None:
            out += [("tax_rate", v["id"]) for v in plan.versions[pair.other["name"].casefold()]]
    return list(dict.fromkeys(out))


# ---------- the choice: which taxes a sale line takes ----------
#
# `tax.compute` asks this for each line of an invoice whose caller names the place. The first that speaks: the
# customer is exempt; the words for the line ("no tax" too); what the web shop charged; the item; the tax of the till,
# or the normal tax of the books on an invoice; nothing. Each doubt is heard: it asks for the owner's Yes (`ask`), or
# it stands in the answer of the action (`tell`).

def _day(d: date) -> str:
    return f"{d:%d %b %Y}"


def _and(names: list[str]) -> str:
    return " and ".join(names)


def _live(v: dict | None) -> bool:
    """A version that takes something: a fixed amount, or a percent above 0."""
    return v is not None and (v["type"] == "fixed" or Decimal(v["rate"]) != 0)


@dataclass
class Pick:
    """What one line takes: the tax versions, where they came from, and the doubts as (code, facts)."""
    taxes: list[dict]
    source: str
    ask: list[tuple[str, dict]] = field(default_factory=list)
    tell: list[tuple[str, dict]] = field(default_factory=list)


class Choice:
    """The facts of one invoice that every line reads: the taxes by name, what the items and the books hold, the
    pairs the books know, the place and the customer."""

    def __init__(self, ctx: Ctx, inp, versions: list[dict], version_for: Callable[[str], dict], currency: str,
                 exempt: bool):
        self.ctx, self.inp, self.day, self.currency = ctx, inp, inp.date, currency
        self.version_for, self.exempt = version_for, exempt
        self.place = inp.place
        self.foreign = currency != ctx.currency
        self.by_id = {v["id"]: v for v in versions}
        self.names = _by_name(versions)
        self.rows = rows_by_item(ctx)
        self.partners: dict[str, str] = {}
        for row in self.rows.values():
            for held, other in pairs_of(row["taxes"]):
                if held in self.by_id and other in self.by_id:
                    a, b = self.by_id[held]["name"].casefold(), self.by_id[other]["name"].casefold()
                    self.partners[a], self.partners[b] = b, a
        normal = self.rows.get(None)
        self.normal = None if normal is None else pairs_of(normal["taxes"])
        ids = sorted({ln.item_id for ln in inp.lines if ln.item_id is not None})
        self.items: dict[str, dict] = {}
        if ids:
            self.items = {r["id"]: dict(r) for r in ctx.conn.execute(select(
                m.item.c.id, m.item.c.name, m.item.c.standard_rate).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id.in_(ids))).mappings()}
        for item_id in ids:
            if item_id not in self.items:
                raise Refusal("ERPClaw has no item with that id in these books.", "item_not_found")
        # the till's list, as each said tax is matched: a name that is no tax here refuses the same way
        self.till = [self.version_for(said) for said in inp.place_taxes] if self.place == "till" else []
        self.charges = any(self._state(name)[0] is not None and _live(self._state(name)[0])
                           and vs[-1]["kind"] in ("sale", "both") for name, vs in self.names.items())

    # -- the taxes by name, on the day of the document

    def _state(self, name_cf: str) -> tuple[dict | None, str]:
        """The version of a tax in force on the document's day, or None and why it cannot be used."""
        versions = self.names.get(name_cf)
        if not versions:
            return None, "is gone"
        if not versions[-1]["active"]:
            return None, "is switched off"
        valid = [v for v in versions if (v["start_date"] is None or v["start_date"] <= self.day)
                 and (v["end_date"] is None or self.day <= v["end_date"])]
        if valid:
            return max(valid, key=rates._start_key), ""
        ends = [v["end_date"] for v in versions if v["end_date"] is not None and v["end_date"] < self.day]
        return None, f"ended on {_day(max(ends))}" if ends else f"is not valid on {_day(self.day)}"

    def _name(self, tax_id: str) -> str:
        return self.by_id[tax_id]["name"] if tax_id in self.by_id else "a tax that is gone"

    def held_of(self, item_id: str | None) -> list[tuple[str, str]] | None:
        row = self.rows.get(item_id) if item_id is not None else None
        return None if row is None else pairs_of(row["taxes"])

    def label(self, ln) -> str:
        if ln.label:
            return ln.label
        if ln.item_id is not None:
            return self.items[ln.item_id]["name"]
        return f"line {ln.line}"

    def held_names(self, held: list[tuple[str, str]]) -> list[str]:
        return [self._name(h) for h, _ in held]

    # -- one line

    def line(self, ln) -> Pick:
        held = self.held_of(ln.item_id)
        if self.exempt:  # the rule of today: an exempt customer pays no tax, whatever was named
            if ln.taxes:
                return Pick([], "exempt", ask=[("exempt_named", {"names": self._said_names(ln.taxes)})])
            return Pick([], "exempt")
        item = self.items.get(ln.item_id) if ln.item_id is not None else None
        unit = ln.rate if ln.rate is not None else (ln.net / ln.quantity if ln.quantity else None)
        # A rate that equals the item's own price is the own price. Never compared: a rate in another currency, and
        # a price that the books took from a price list (on this document, or on the order or quote it comes from:
        # their line keeps that mark, and then the rate is "kept_listed"). A kept rate with no mark (an order or a
        # quote from before the mark) is compared too, and the answer says so. This is exact only while the own price
        # of an item cannot change (only create_item writes it): a release that lets it change must store on each
        # order and quote line that its rate was the own price, and read that mark here.
        same = (item is not None and ln.price_from in (None, "said", "kept") and not self.foreign
                and unit is not None and unit == to_decimal(item["standard_rate"]))
        own = same or ln.price_from == "own"
        kept = ln.price_from in ("kept", "kept_listed")
        words = "shop" if self.place == "shop" else "said"
        if ln.taxes:
            taxes = [self.version_for(said) for said in ln.taxes]
            tell: list[tuple[str, dict]] = []
            if held is not None:
                try:
                    mine = self.by_item(ln, held, own)[0]
                    differs = sorted({v["name"].casefold() for v in mine}) != \
                        sorted({v["name"].casefold() for v in taxes})
                except Refusal:
                    differs = True
                if differs:
                    tell.append(("not_items_tax", {"said": taxes, "held": held}))
                self._set_later(ln, held, tell)
            return self._rates(Pick(taxes, words, [], tell))
        lasting = held == [] or (held is None and self.normal == [])
        if ln.no_tax:
            ask, tell = [], []
            if self.place not in ("till", "shop") and self.charges and not lasting:
                ask.append(("no_tax_said", {"held": held}))
            if self.place in ("till", "shop") and held and any(_live(self._state(self._name(h).casefold())[0])
                                                                for h, _ in held):
                tell.append(("shop_none" if self.place == "shop" else "no_tax_named", {"held": held}))
            elif self.place == "shop" and held is None and self.charges:
                tell.append(("shop_none", {"held": None}))
            return Pick([], "shop" if self.place == "shop" else "no_tax", ask, tell)
        if held is not None:
            taxes, ask = self.by_item(ln, held, own)
            tell = []
            self._set_later(ln, held, tell)
            if same:
                tell.append(("own_price", {"own": to_decimal(item["standard_rate"]), "taxes": taxes}))
            pick = Pick(taxes, "item", ask, tell)
        elif self.place == "till":
            if self.till:
                pick = Pick(list(self.till), "till", tell=[("till_tax", {"taxes": self.till})])
            elif self.charges:
                pick = Pick([], "till", tell=[("till_none", {})])
            else:
                pick = Pick([], "none")
        elif self.normal:
            pick = Pick(self._normal(), "books", tell=[("books_tax", {})])
        elif self.normal is not None and self.charges:
            pick = Pick([], "books", tell=[("books_none", {})])
        elif self.charges:
            pick = Pick([], "missing", ask=[("missing", {})])
        else:
            pick = Pick([], "none")
        if kept and any(_live(v) and not v["price_included"] for v in pick.taxes):
            pick.tell.append(("more_than_kept", {}))
        return self._rates(pick)

    def _said_names(self, said: list[str]) -> list[str]:
        out = []
        for name in said:
            try:
                found = self.version_for(name)["name"]
            except Refusal:
                found = name
            if found not in out:
                out.append(found)
        return out

    def _normal(self) -> list[dict]:
        out = []
        for held, _ in self.normal:
            name = self._name(held)
            version, why = self._state(name.casefold())
            if version is None:
                raise Refusal(f"The normal tax of these books is {name}, which {why}. Set another normal tax with "
                              "set_item_tax, or name the tax for this line.", "item_tax_unusable")
            out.append(version)
        return out

    def _set_later(self, ln, held, tell: list) -> None:
        set_on = self.rows[ln.item_id]["set_on"]
        if self.day < set_on:
            tell.append(("set_later", {"held": held, "set_on": set_on}))

    def _form(self, own: bool) -> list[tuple[str, dict | None]]:
        """The place's list of taxes that says the form: the till's list at the till, else the normal tax of the
        books for a price that is not the item's own; an own price keeps the form the item holds."""
        if self.place == "till":
            return [(v["name"].casefold(), v) for v in self.till]
        if own or not self.normal:
            return []
        return [(self._name(h).casefold(), self._state(self._name(h).casefold())[0]) for h, _ in self.normal]

    def by_item(self, ln, held: list[tuple[str, str]], own: bool) -> tuple[list[dict], list[tuple[str, dict]]]:
        """The item's taxes in the form of the place. The other form is the one stored in the pair, never one found
        by its percent. A tax with a fixed amount and a 0% tax have one form only."""
        form = self._form(own)
        names = {name for name, _ in form}
        kinds = {bool(v["price_included"]) for _, v in form if _live(v) and v["type"] != "fixed"}
        out, ask = [], []
        for held_id, other_id in held:
            held_name = self._name(held_id)
            other_name = self._name(other_id) if other_id else None
            version, _ = self._state(held_name.casefold())
            pick = held_name
            if version is None or version["type"] == "fixed" or not _live(version):
                pass
            elif held_name.casefold() not in names and other_name is not None and other_name.casefold() in names:
                pick = other_name
            elif held_name.casefold() not in names and len(kinds) == 1 and bool(version["price_included"]) not in kinds:
                pick = other_name
                if pick is None:
                    raise Refusal(self._form_words(ln, held_name, version, kinds), "item_tax_form")
            elif self.place != "till" and not own and not kinds and version["price_included"] and other_name:
                ask.append(("form_guessed", {"tax": version}))
            chosen, why = self._state(pick.casefold())
            if chosen is None or chosen["kind"] == "purchase":
                why = why or "is a tax for purchases"
                first = (f"{self.label(ln)} holds {pick}, which {why}." if pick == held_name else
                         f"{self.label(ln)} holds {held_name}. Its other form {pick} {why}.")
                raise Refusal(f"{first} Give the item another tax, or name the tax for this line.",
                              "item_tax_unusable")
            out.append(chosen)
        return out, ask

    def _form_words(self, ln, held_name: str, version: dict, kinds: set[bool]) -> str:
        has = "in the price" if version["price_included"] else "on top"
        wants = "with the tax in them" if True in kinds else "with the tax on top"
        where = "this till has prices" if self.place == "till" else "the normal tax of these books has prices"
        return (f"{self.label(ln)} holds {held_name} ({has}), and {where} {wants}. "
                "Name the other form with set_item_tax.")

    def _rates(self, pick: Pick) -> Pick:
        """Two forms of one tax with two rates on the day: one of them is old. Whatever gave the tax."""
        for v in pick.taxes:
            partner = self.partners.get(v["name"].casefold())
            other = self._state(partner)[0] if partner else None
            if other is not None and other["type"] == v["type"] == "percent" and \
                    Decimal(other["rate"]) != Decimal(v["rate"]):
                pick.ask.append(("two_rates", {"tax": v, "other": other}))
        return pick

    # -- the words, once the figures are known

    def words(self, ln, pick: Pick, row: dict, customer: str) -> tuple[list[dict], list[dict]]:
        tell = [self._word(ln, code, facts, row, customer) for code, facts in pick.tell]
        return ([self._word(ln, code, facts, row, customer) for code, facts in pick.ask],
                [w for w in tell if w["text"] or w["code"] != "own_price"])

    def _money(self, value: Decimal, figures: list[str]) -> str:
        q = quantize(value, self.currency)
        figures.append(format(q, "f"))
        return fmt(q, self.currency)

    def _word(self, ln, code: str, facts: dict, row: dict, customer: str) -> dict:
        label, figures = self.label(ln), []
        if code == "missing":
            text = f"No tax on {label} (line {ln.line}). If tax is due, name it and ask for a new card."
        elif code in ("no_tax_said", "no_tax_named"):
            held = facts["held"] or []
            text = f"No tax on {label}, as named." + (f" It holds {_and(self.held_names(held))}." if held else "")
        elif code == "shop_none":
            text = (f"The web shop charged none on {label}. The item holds {_and(self.held_names(facts['held']))}."
                    if facts["held"] else f"The web shop charged none on {label}, and it has no tax of its own.")
        elif code == "form_guessed":
            tax = facts["tax"]
            amount = next(Decimal(t["amount"]) for t in row["taxes"] if t["tax_id"] == tax["id"])
            text = (f"{tax['name']} is taken as in the price {self._money(ln.net, figures)} ({label}): "
                    f"{self._money(amount, figures)}. If it comes on top, name that tax. To end this question, set "
                    "the normal tax with set_item_tax.")
        elif code == "two_rates":
            tax, other = facts["tax"], facts["other"]
            text = (f"{tax['name']} is {tax['rate']}% on this day, and {other['name']} is {other['rate']}%. One of "
                    "them is old. Correct it with change_tax_rate.")
        elif code == "exempt_named":
            text = f"{customer} is exempt: {_and(facts['names'])} left out. To charge it, clear the exemption first."
        elif code == "till_tax":
            text = (f"{label} has no tax of its own, so it took the till's "
                    f"{_and([v['name'] for v in facts['taxes']])}.")
        elif code == "till_none":
            text = f"{label} has no tax of its own, and the till has none."
        elif code == "books_tax":
            text = f"{label} took the normal tax of the books, {_and(self.held_names(self.normal))}."
        elif code == "books_none":
            text = f"{label} has no tax: that is the normal tax of these books."
        elif code == "own_price":
            text = self._own_words(ln, facts["own"], facts["taxes"], row, figures)
        elif code == "set_later":
            names = _and(self.held_names(facts["held"])) or "no tax"
            text = f"{label}: {names}, set on {_day(facts['set_on'])}, after the day of this invoice."
        elif code == "not_items_tax":
            said = _and(sorted({v["name"] for v in facts["said"]}))
            holds = _and(self.held_names(facts["held"])) or "no tax"
            text = f"{said} on {label}, as named. {label} holds {holds}."
        else:  # more_than_kept: said once for the document
            text = ""
        return {"code": code, "text": text, "figures": figures}

    def _own_words(self, ln, own: Decimal, taxes: list[dict], row: dict, figures: list[str]) -> str:
        """The item's own price and what it holds on this line. The tax is the tax of the line, the figure that stands
        in the row of the item. A tax of 0.00 on the line says nothing: the row says it."""
        label = self.label(ln)
        price = self._money_rate(own, figures)
        if not taxes:
            return f"{label}: {price} is the item's own price, and it holds no tax."
        ids = {v["id"] for v in taxes}
        tax = sum((Decimal(t["amount"]) for t in row["taxes"] if t["tax_id"] in ids), Decimal(0))
        if tax == 0:
            figures.clear()
            return ""
        names = _and([v["name"] for v in sorted(taxes, key=lambda v: v["name"])])
        inside = {bool(v["price_included"]) for v in taxes}
        many = len(taxes) > 1
        how = ("are in it" if many else "is in it") if inside == {True} else \
            ("come on top" if many else "comes on top") if inside == {False} else "come with it"
        return f"{label}: {price} is the item's own price, so {names} {how} ({self._money(tax, figures)} on this line)."

    def _money_rate(self, value: Decimal, figures: list[str]) -> str:
        figures.append(format(value, "f"))
        return fmt_rate(value, self.currency)

    def more_than_kept(self, kept: list[tuple[object, dict, Pick]]) -> dict:
        """The order or quote said less than this invoice, because a tax comes on top."""
        figures: list[str] = []
        said = sum((quantize(ln.net, self.currency) for ln, _, _ in kept), Decimal(0))
        now = sum((Decimal(row["base"]) + sum((Decimal(t["amount"]) for t in row["taxes"]), Decimal(0))
                   for _, row, _ in kept), Decimal(0))
        names = sorted({v["name"] for _, _, pick in kept for v in pick.taxes if _live(v) and not v["price_included"]})
        text = (f"The {self.inp.kept_from} said {self._money(said, figures)}. With {_and(names)} on top this invoice "
                f"is {self._money(now, figures)}.")
        return {"code": "more_than_kept", "text": text, "figures": figures}


# ---------- services ----------

class ItemsWithoutTaxIn(ServiceModel):
    pass


class ItemsWithoutTaxOut(ServiceModel):
    count: int
    words: str


def items_without_tax_fn(ctx: Ctx, inp: ItemsWithoutTaxIn) -> dict:
    n = len(items_without_tax(ctx))
    return {"count": n, "words": without_words(n) if n else ""}


class ItemRowsIn(ServiceModel):
    item_ids: list[str] = Field(default_factory=list, max_length=200)


class ItemRowsOut(ServiceModel):
    ids: list[str]


def item_rows_fn(ctx: Ctx, inp: ItemRowsIn) -> dict:
    """The ids of the rows that decide the tax of these items on an invoice: the normal tax of the books and the
    row of each item that holds one, so that a card waiting on them ends when one changes."""
    rows = rows_by_item(ctx)
    return {"ids": [rows[key]["id"] for key in (None, *sorted(set(inp.item_ids))) if key in rows]}


class PurchaseTaxesIn(ServiceModel):
    item_ids: list[str] = Field(default_factory=list, max_length=200)
    day: date  # the day of the purchase order: the taxes must be usable then


class PurchaseTaxRow(ServiceModel):
    item_id: str
    row_id: str
    names: list[str]  # the taxes the item holds for purchases; the empty list is "no tax"


class PurchaseTaxesOut(ServiceModel):
    rows: list[PurchaseTaxRow]


def purchase_taxes_fn(ctx: Ctx, inp: PurchaseTaxesIn) -> dict:
    """What each of these items holds for purchases, by tax name, for an order that takes it. An item that holds
    nothing is left out. A held tax that is off or has ended, or is not valid on the day, refuses with the name of
    the item and of the tax: it never becomes "no tax". In US books items hold none (the tax on a bill is part of
    the cost), so the answer is empty."""
    if not inp.item_ids or us_books(ctx):
        return {"rows": []}
    rows = rows_by_item(ctx, PURCHASE)
    versions = _by_name(rates._company_rates(ctx))
    by_id = {v["id"]: v for vs in versions.values() for v in vs}
    items = {r["id"]: r["name"] for r in ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(sorted(set(inp.item_ids))))).mappings()}
    out = []
    for item_id in sorted(set(inp.item_ids)):
        row = rows.get(item_id)
        if row is None:
            continue
        names: list[str] = []
        for held, _ in pairs_of(row["taxes"]):
            tax = by_id.get(held)
            vs = versions.get(tax["name"].casefold()) if tax is not None else None
            why = None
            if not vs:
                why = "is gone"
            elif not vs[-1]["active"]:
                why = "is switched off"
            elif vs[-1]["kind"] == "sale":
                why = "is a tax for sales"
            else:
                valid = [v for v in vs if (v["start_date"] is None or v["start_date"] <= inp.day)
                         and (v["end_date"] is None or inp.day <= v["end_date"])]
                if not valid:
                    ended = [v["end_date"] for v in vs if v["end_date"] is not None and v["end_date"] < inp.day]
                    why = f"ended on {_day(max(ended))}" if ended else f"is not valid on {_day(inp.day)}"
            if why is not None:
                label = tax["name"] if tax is not None else "a tax"
                raise Refusal(f"{items.get(item_id, 'The item')} holds {label} for purchases, which {why}. "
                              "Give the item another tax with set_item_tax, or name the tax for this line.",
                              "item_tax_unusable")
            names.append(tax["name"])
        out.append({"item_id": item_id, "row_id": row["id"], "names": names})
    return {"rows": out}


SERVICES = [Service("items_without_tax", "read", ItemsWithoutTaxIn, ItemsWithoutTaxOut, items_without_tax_fn),
            Service("item_rows", "read", ItemRowsIn, ItemRowsOut, item_rows_fn),
            Service("purchase_taxes", "read", PurchaseTaxesIn, PurchaseTaxesOut, purchase_taxes_fn)]

CONTRACTS = [
    WriteContract(
        "set_item_tax", "tax", "write",
        "Set the tax that items hold for sales, or the normal tax of the books: a tax, two forms of one tax, "
        "'no tax', or clear it. Items by name, or all items that hold no tax yet.", SetItemTax,
        preview=preview_set_item_tax, commit=commit_set_item_tax, find_by_operation_key=rates._committed,
        read_set=read_set_set_item_tax, moves_money=False, policy_class="ask",
        amounts=("tax_in_price", "own_price"),
        no_date_reason={"en": "storing the tax of an item posts nothing."}),
]
