"""Kits: a stock item with a bill of materials, built from its components on one card with one posting, and unbuilt
into them again at the build's own cost; and the two reads of the bills of materials.

A build consumes each component through stock's consume service, at its book cost, and receives the kit through
stock's receive-at-value service at exactly the components' consumed total, so the kit's value equals their cost to
the cent. The posting holds the inventory lines alone: the kit's warehouse account is debited, each component's
credited; no cost of goods sold, no income, no tax. A build never goes through an issue.

An unbuild takes the kit back out against the build's kit receipt line (stock's return out, at the cost stock gives
for that quantity) and receives the components again at values that share that cost by the build's consumed
shares, on a running total over the build's unbuilds; the last paying component takes the rest, so the posting
balances to the cent. An unbuild makes its own posting; it never reverses the build's.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import approvals, ledger, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import fmt_qty, quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service
from erpclaw_core.units import stock_quantity

from erpclaw_manufacturing import tables as t
from erpclaw_manufacturing.contracts.bom import (QTY, item_id, item_names, latest_revision, revision_lines,
                                                 warehouse_id)

BUILD, UNBUILD = "build_kit", "unbuild_kit"
BUILD_VOUCHER, UNBUILD_VOUCHER = "mfg_kit_build", "mfg_kit_unbuild"
ZERO = Decimal(0)
LANGUAGE = "en"
TEXT = {"en": {
    "no_bom": "{item} has no bill of materials to build from.",
    "changed": "The bill of materials for {item} changed while this card was open. Open the card again.",
    "too_many": "Only {left} of the {built} built on {number} can still be unbuilt.",
    "quantity": "The quantity {value} is not a valid positive quantity with at most four decimal places. "
                "What quantity should I use?",
    "not_part": "{component} is not a component of the bill of materials for {kit}.",
    "unit_split": "{qty} {stock_unit} of {item} is not a whole number of {unit} at four places. "
                  "Leave the unit out, or name another.",
    "build_title": "Build kits", "unbuild_title": "Unbuild kits", "date": "Date", "kit": "Kit",
    "bom": "Bill of materials", "revision": "revision {rev_no}", "kit_value": "Kit value",
    "build_value": "{value} {currency}, the components' cost",
    "component": "{qty} {unit} at book cost {cost} {currency}",
    "back": "{qty} {unit} back at {value} {currency}",
    "build_line": "{qty} {unit} of {item} into {warehouse}",
    "unbuild_line": "{qty} {unit} of {item} out of {warehouse}, of the {built} built on {number}",
    "kit_out": "{value} {currency}, the kits' cost on {number}",
    "book": "{number} {name}: {side} {amount} {currency}",
    "no_posting_book": "The goods cost nothing at book cost; stock moves, but nothing posts to the ledger.",
    "built": "Built {qty} {unit} of {item} in {warehouse} from its components at {value} {currency}, {number}, "
             "dated {day}.",
    "unbuilt": "Unbuilt {qty} {unit} of {item} built on {build} into its components at {value} {currency}, "
               "{number}, dated {day}.",
    "today": "{iso}: you did not send date, so today is used.",
    "boms": "Bills of materials ({count}).", "no_boms": "There are no bills of materials.",
    "bom_row": "{n}. {item}: revision {rev_no}, {lines} {word}, made in {warehouse}",
    "no_item_bom": "{item} has no bill of materials.",
    "no_revision": "No bill of materials revision has the id {revision}.",
    "ask_bom": "Name the finished item or the revision id.",
    "bom_head": "{item}: revision {rev_no} of {latest}, {state}, made in {warehouse}, for one {unit}.",
    "latest": "the latest", "not_latest": "not the latest",
    "bom_part": "{component}: {qty}",
}}


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


def _day(when: dt.date) -> str:
    return f"{when.day} {when:%b %Y}"


def _qty(said: str, field: str = "quantity") -> Decimal:
    """A positive quantity with at most four places and fourteen whole digits, read from its text alone."""
    text = (said or "").strip()
    if not re.fullmatch(QTY, text) or not any(c in "123456789" for c in text):
        raise Refusal(say("quantity", value=said), "bad_quantity", field=field, value=said)
    return Decimal(text)


def _rounded(a: Decimal, b: Decimal, divisor: Decimal, currency: str) -> Decimal:
    """round(a x b / divisor) half-up at the currency's scale, exact before its one rounding."""
    with localcontext() as context:
        context.prec = 60
        return quantize(a * b / divisor, currency)


def _item(ctx: Ctx, said: str) -> dict | None:
    found = item_id(ctx, said)
    row = ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id,
                                                m.item.c.id == found)).mappings().first()
    return None if row is None else dict(row)


def _stock(ctx: Ctx, service: str, args: dict) -> dict:
    return call_service(ctx, "manufacturing", f"stock.{service}", args)


def _accounts(ctx: Ctx, ids) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(list(ids)))).mappings()}


def _lines(stock_lines: list[dict]) -> list[ledger.Line]:
    return [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in stock_lines]


def _book(ctx: Ctx, sh: Shown, posting: list[ledger.Line]) -> None:
    """One book line for each posting line, in posting order; none when nothing posts."""
    if not posting:
        sh.book(say("no_posting_book"))
        return
    accounts = _accounts(ctx, {ln.account_id for ln in posting})
    for ln in posting:
        side, value = ("debit", ln.debit) if ln.debit else ("credit", ln.credit)
        account = accounts[ln.account_id]
        sh.book(say("book", number=account["number"], name=account["name"], side=side, amount=sh.amount(value),
                    currency=ctx.currency))


def _rows(sh: Shown, rows: list[dict] | None) -> None:
    for row in rows or []:
        sh.line(row["label"], row["value"])


def _committed(ctx: Ctx, key: str, name: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == name)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


def _token(card, rows) -> str:
    return hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": sorted(rows)}, sort_keys=True,
                                     default=str).encode()).hexdigest()


def _kit_number(ctx: Ctx, when: dt.date) -> str:
    """The next number of the kit vouchers' one series: a build and an unbuild each take one."""
    return next_number(ctx, "KB", when)


# ---------------------------------------------------------------- the card's revision

def _claimed_card(ctx: Ctx) -> str | None:
    """While an approval rechecks its card, the card it claimed in this transaction: the build card marked consumed
    whose outcome is not written yet (core writes the outcome in the same transaction as the claim, so a consumed
    card with no outcome is the one being approved now)."""
    a, o = m.approval, m.operation_outcome
    rows = ctx.conn.execute(select(a.c.id).where(
        a.c.company_id == ctx.company_id, a.c.contract == BUILD, a.c.status == "consumed",
        ~select(o.c.key).where(o.c.approval_id == a.c.id).exists())).scalars().all()
    return rows[0] if len(rows) == 1 else None


def _card_revision(ctx: Ctx) -> str | None:
    """The bill of materials revision the build card was made from, as its read set holds it: read inside the
    approval of the card (its recheck and its commit); None outside one."""
    approval_id = approvals.committing(ctx)
    if approval_id is None and ctx.extra.get("approval_recheck"):
        approval_id = _claimed_card(ctx)
    if approval_id is None:
        return None
    raw = ctx.conn.execute(select(m.approval.c.read_set_json).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id)).scalar_one_or_none()
    return next((key for table, key, _ in json.loads(raw or "[]") if table == "mfg_bom_rev"), None)


# ---------------------------------------------------------------- build_kit

class KitPart(Input):
    component: str = Field(min_length=1, max_length=200, description="The component these details are for.")
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot the component is taken from, only if the owner named one.")
    serial: str | None = Field(default=None, min_length=1, max_length=60,
                               description="The serial number of a single unit of the component.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="The unit the component is taken in, e.g. box. Leave out for its stock unit.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin the component is taken from, only if the owner named one.")


class BuildKit(Input):
    item: str = Field(min_length=1, max_length=200, description="The kit to build: a stock item with a bill of "
                                                                 "materials.")
    quantity: str = Field(min_length=1, max_length=40, description="How many kits to build.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="Where the kits are built; leave out for the bill of materials' warehouse.")
    date: dt.date | None = None
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot the built kits go into, only if the owner named one.")
    expiry: dt.date | None = Field(default=None, description="The expiry date of the kits' lot, if it has one.")
    serial: str | None = Field(default=None, min_length=1, max_length=60,
                               description="The serial number of a single kit.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin the built kits are put away into, only if the owner named one.")
    components: list[KitPart] = Field(default_factory=list, max_length=20,
                                      description="Details for components that need them: lot, serial, unit or bin.")


@dataclass
class Part:
    item: dict
    qty: Decimal
    consume: dict  # the consume line, as the stock service takes it
    preview: dict = field(default_factory=dict)

    @property
    def cost(self) -> Decimal:
        return sum((Decimal(line["cost"]) for line in self.preview["lines"]), ZERO)


@dataclass
class BuildPlan:
    kit: dict
    qty: Decimal
    warehouse: dict
    date: dt.date
    rev: dict
    parts: list[Part]
    total: Decimal
    receive: dict  # the receipt line
    received: dict  # the receipt's preview
    posting: list[ledger.Line]
    read_set: list[tuple[str, str]]


def _in_unit(ctx: Ctx, item: dict, qty: Decimal, unit: str) -> str:
    """The stock quantity said in the named unit, exactly as the consume service converts it back: a quantity the
    unit cannot say at four places is refused, never rounded into another quantity."""
    factor = stock_quantity(ctx, item, Decimal(1), unit).factor
    scaled = Fraction(qty) / Fraction(factor) * 10_000
    text = fmt_qty(Decimal(scaled.numerator).scaleb(-4)) if scaled.denominator == 1 else None
    if text is None or not re.fullmatch(QTY, text) or \
            stock_quantity(ctx, item, Decimal(text), unit).stock_quantity != qty:
        raise Refusal(say("unit_split", qty=fmt_qty(qty), stock_unit=item["unit"], item=item["name"], unit=unit),
                      "bad_quantity", field="unit", value=unit)
    return text


def _warehouse_row(ctx: Ctx, kit: dict, wh: str) -> dict:
    found = _stock(ctx, "stock_on_hand", {"item": kit["id"], "warehouse": wh})["warehouses"][0]
    return {"id": found["warehouse"], "name": found["name"]}


def plan_build(ctx: Ctx, inp: BuildKit, *, rev: dict | None = None) -> BuildPlan:
    """The whole build, checked and valued by stock's previews, writing nothing: the kit and its bill of materials
    (the revision given, else the latest), each component's consume line and cost, the kit's receipt at their total,
    the posting and the read set."""
    kit = _item(ctx, inp.item)
    if rev is None:
        rev = None if kit is None else latest_revision(ctx, kit["id"])
    if kit is None or rev is None:
        raise Refusal(say("no_bom", item=kit["name"] if kit else inp.item.strip()), "mfg_no_bom",
                      item=kit["name"] if kit else inp.item.strip())
    rev = dict(rev)
    qty = _qty(inp.quantity)
    wh = _warehouse_row(ctx, kit, rev["warehouse_id"] if inp.warehouse is None else
                        warehouse_id(ctx, kit["id"], inp.warehouse))
    when = inp.date or ctx.today
    bom = revision_lines(ctx, rev["id"])
    details = {}
    for n, said in enumerate(inp.components):
        found = item_id(ctx, said.component)
        if found not in {r["component_item_id"] for r in bom}:
            text = say("not_part", component=said.component, kit=kit["name"])
            raise Refusal(f"components.{n}.component: {text}", "invalid_field", field=f"components.{n}.component")
        details[found] = said
    parts = []
    for row in bom:
        item = dict(ctx.conn.execute(select(m.item).where(m.item.c.id == row["component_item_id"])).mappings().one())
        need = Decimal(row["qty"]) * qty
        said = details.get(item["id"])
        unit = (said.unit or "").strip() or None if said else None
        line = {"item": item["id"], "warehouse": wh["id"],
                "qty": _in_unit(ctx, item, need, unit) if unit else fmt_qty(need),
                "lot": said.lot if said else None, "serial": said.serial if said else None, "unit": unit,
                "bin": said.bin if said else None}
        part = Part(item, need, line)
        part.preview = _stock(ctx, "preview_consume", {"voucher_type": BUILD_VOUCHER, "voucher": "card",
                                                       "posting_date": when.isoformat(), "lines": [line]})
        parts.append(part)
    total = sum((p.cost for p in parts), ZERO)
    receive = {"item": kit["id"], "warehouse": wh["id"], "qty": fmt_qty(qty), "value": format(total, "f"),
               "lot": inp.lot, "serial": inp.serial, "expiry": inp.expiry.isoformat() if inp.expiry else None,
               "bin": inp.bin}
    received = _stock(ctx, "preview_receive_at_value", {"voucher_type": BUILD_VOUCHER, "voucher": "card",
                                                        "posting_date": when.isoformat(), "line": receive})
    posting = _lines(received["ledger_lines"]) + [ln for p in parts for ln in _lines(p.preview["ledger_lines"])]
    if posting:
        ledger.check_post(ctx, when, BUILD_VOUCHER, None, posting)
    rows = {("company", ctx.company_id), ("item", kit["id"]), ("mfg_bom_rev", rev["id"]),
            *(("mfg_bom_line", r["id"]) for r in bom), *(("item", p.item["id"]) for p in parts),
            *(tuple(r) for p in parts for r in p.preview["read_set"]), *(tuple(r) for r in received["read_set"])}
    return BuildPlan(kit, qty, wh, when, rev, parts, total, receive, received, posting, sorted(rows))


def _build_revision(ctx: Ctx) -> dict | None:
    """The revision a build card shows: inside the card's own approval, the one the card was made from, so the
    approval reaches the commit, which refuses a newer one; else the latest."""
    if not ctx.extra.get("approval_recheck"):
        return None
    pinned = _card_revision(ctx)
    if pinned is None:
        return None
    return ctx.conn.execute(select(t.revision).where(t.revision.c.company_id == ctx.company_id,
                                                     t.revision.c.id == pinned)).mappings().first()


def preview_build(ctx: Ctx, inp: BuildKit) -> Preview:
    plan = plan_build(ctx, inp, rev=_build_revision(ctx))
    sh = Shown(ctx.currency)
    sh.title(say("build_title"))
    sh.line(say("date"), _day(plan.date))
    sh.line(say("kit"), say("build_line", qty=fmt_qty(plan.qty), unit=plan.kit["unit"], item=plan.kit["name"],
                            warehouse=plan.warehouse["name"]))
    sh.line(say("bom"), say("revision", rev_no=plan.rev["rev_no"]))
    for part in plan.parts:
        sh.line(part.item["name"], say("component", qty=fmt_qty(part.qty), unit=part.item["unit"],
                                       cost=sh.amount(part.cost), currency=ctx.currency))
        for line in part.preview["lines"]:
            _rows(sh, line.get("card_rows"))
    _rows(sh, plan.received["line"].get("card_rows"))
    for said in plan.received.get("warnings", []):
        sh.warning(said)
    sh.line(say("kit_value"), say("build_value", value=sh.amount(plan.total), currency=ctx.currency))
    _book(ctx, sh, plan.posting)
    if inp.date is None:
        iso = plan.date.isoformat()
        sh.filled("date", iso, "today", say("today", iso=iso))
    card = sh.card()
    return Preview(card, _token(card, plan.read_set), needs=ApprovalNeeds(amount=quantize(plan.total, ctx.currency)))


def read_set_build(ctx: Ctx, inp: BuildKit) -> list[tuple[str, str]]:
    return plan_build(ctx, inp, rev=_build_revision(ctx)).read_set


def commit_build(ctx: Ctx, inp: BuildKit, key: str) -> Result:
    kit = _item(ctx, inp.item)
    latest = None if kit is None else latest_revision(ctx, kit["id"])
    if kit is None or latest is None:
        plan_build(ctx, inp)  # refuses as the card does
    shown = _card_revision(ctx)
    if shown is not None and shown != latest["id"]:
        raise Refusal(say("changed", item=kit["name"]), "mfg_bom_changed", item=kit["name"])
    plan = plan_build(ctx, inp, rev=latest)
    voucher = new_id()
    number = _kit_number(ctx, plan.date)
    stamp = {"voucher_type": BUILD_VOUCHER, "voucher": voucher, "posting_date": plan.date.isoformat()}
    credits, costs = [], []
    for part in plan.parts:
        out = _stock(ctx, "consume", {**stamp, "lines": [part.consume]})
        credits += _lines(out["ledger_lines"])
        costs.append(sum((Decimal(line["cost"]) for line in out["lines"]), ZERO))
    total = sum(costs, ZERO)
    got = _stock(ctx, "receive_at_value", {**stamp, "line": {**plan.receive, "value": format(total, "f")}})
    posting = _lines(got["ledger_lines"]) + credits
    posted = ledger.post(ctx, plan.date, BUILD_VOUCHER, voucher, posting, operation_key=key) if posting else None
    components = [{"item": part.item["id"], "qty": fmt_qty(part.qty), "cost": format(cost, "f"),
                   "lot": part.consume["lot"]} for part, cost in zip(plan.parts, costs)]
    ctx.conn.execute(t.kit_build.insert().values(
        id=voucher, company_id=ctx.company_id, number=number, kit_item_id=plan.kit["id"],
        warehouse_id=plan.warehouse["id"], qty=fmt_qty(plan.qty), total_cost=format(total, "f"),
        rev_id=plan.rev["id"], posting_id=None if posted is None else posted.posting_id, kit_line_no=got["line_no"],
        components=json.dumps(components, sort_keys=True), posting_date=plan.date, created_at=now()))
    sh = Shown(ctx.currency)
    value = sh.amount(total, "value", number)
    return Result(say("built", qty=fmt_qty(plan.qty), unit=plan.kit["unit"], item=plan.kit["name"],
                      warehouse=plan.warehouse["name"], value=value, currency=ctx.currency, number=number,
                      day=_day(plan.date)),
                  {"voucher_type": BUILD_VOUCHER, "voucher_id": voucher, "number": number,
                   "posting_date": plan.date.isoformat(), "value": format(total, "f")}, [value], sh.amounts)


# ---------------------------------------------------------------- unbuild_kit

class UnbuildKit(Input):
    build: str = Field(min_length=1, max_length=40, description="The kit build to unbuild, by its number "
                                                                "(KB-...).")
    quantity: str = Field(min_length=1, max_length=40, description="How many of the built kits to unbuild.")
    date: dt.date | None = None


@dataclass
class UnbuildPlan:
    build: dict
    kit: dict
    warehouse: dict
    qty: Decimal
    date: dt.date
    out: dict  # the kit's return out, as stock previews it
    back: list[tuple[dict, dict, Decimal]]  # each component: (item, its receipt line, its value)
    posting: list[ledger.Line]
    read_set: list[tuple[str, str]]


def _build_row(ctx: Ctx, said: str) -> dict | None:
    text = said.strip()
    b = t.kit_build
    row = ctx.conn.execute(select(b).where(b.c.company_id == ctx.company_id, b.c.number == text.upper())
                           ).mappings().first()
    if row is None:
        row = ctx.conn.execute(select(b).where(b.c.company_id == ctx.company_id, b.c.id == text)).mappings().first()
    return None if row is None else dict(row)


def unbuilt(ctx: Ctx, build_id: str) -> tuple[Decimal, Decimal]:
    """What earlier unbuilds of the build took: their quantity and their value."""
    u = t.kit_unbuild
    rows = ctx.conn.execute(select(u.c.qty, u.c.value).where(u.c.company_id == ctx.company_id,
                                                             u.c.build_id == build_id)).all()
    return sum((Decimal(r.qty) for r in rows), ZERO), sum((Decimal(r.value) for r in rows), ZERO)


def shares(costs: list[Decimal], before: Decimal, value: Decimal, currency: str) -> list[Decimal]:
    """Each component's part of an unbuild's value: the components' consumed costs share the kits' running total
    out (`before`, what earlier unbuilds took, plus `value`), each component's running part round(cost x total out /
    consumed total) less what earlier unbuilds gave it; everything out gives each its whole cost. The last
    component that cost something takes the rest of `value`, so the parts add up to it."""
    consumed = sum(costs, ZERO)
    paying = [n for n, cost in enumerate(costs) if cost > 0]
    last = paying[-1] if paying else len(costs) - 1

    def running(cost: Decimal, out: Decimal) -> Decimal:
        if out >= consumed:
            return cost
        return _rounded(cost, out, consumed, currency) if out > 0 else ZERO

    parts = [ZERO if n == last or cost == 0 else running(cost, before + value) - running(cost, before)
             for n, cost in enumerate(costs)]
    parts[last] = value - sum(parts, ZERO)
    return parts


def plan_unbuild(ctx: Ctx, inp: UnbuildKit, *, voucher: str = "card") -> UnbuildPlan:
    build = _build_row(ctx, inp.build)
    when = inp.date or ctx.today
    qty = _qty(inp.quantity)
    if build is None:  # stock names no receipt for a document it does not know, in its own words
        _stock(ctx, "preview_return_out", {"voucher_type": UNBUILD_VOUCHER, "voucher": voucher,
                                           "posting_date": when.isoformat(),
                                           "original": {"voucher": inp.build.strip(), "line": 1},
                                           "qty": fmt_qty(qty)})
        raise RuntimeError("stock returned goods against a document it does not know")
    taken, before = unbuilt(ctx, build["id"])
    built = Decimal(build["qty"])
    if qty > built - taken:
        raise Refusal(say("too_many", left=fmt_qty(built - taken), built=fmt_qty(built), number=build["number"]),
                      "mfg_unbuild_too_many", left=fmt_qty(built - taken), built=fmt_qty(built),
                      number=build["number"])
    kit = dict(ctx.conn.execute(select(m.item).where(m.item.c.id == build["kit_item_id"])).mappings().one())
    wh = _warehouse_row(ctx, kit, build["warehouse_id"])
    stamp = {"voucher_type": UNBUILD_VOUCHER, "voucher": voucher, "posting_date": when.isoformat()}
    out = _stock(ctx, "preview_return_out", {**stamp, "original": {"voucher": build["id"],
                                                                   "line": build["kit_line_no"]},
                                             "qty": fmt_qty(qty)})
    components = json.loads(build["components"])
    values = shares([Decimal(c["cost"]) for c in components], before, Decimal(out["cost"]), ctx.currency)
    back, rows = [], {("company", ctx.company_id), ("mfg_kit_build", build["id"]), ("item", kit["id"]),
                      *(tuple(r) for r in out["read_set"])}
    for c, value in zip(components, values):
        item = dict(ctx.conn.execute(select(m.item).where(m.item.c.id == c["item"])).mappings().one())
        with localcontext() as context:
            context.prec = 60
            line = {"item": item["id"], "warehouse": wh["id"], "qty": fmt_qty(Decimal(c["qty"]) * qty / built),
                    "value": format(value, "f"), "lot": c.get("lot")}
        seen = _stock(ctx, "preview_receive_at_value", {**stamp, "line": line})
        rows.update(tuple(r) for r in seen["read_set"])
        rows.add(("item", item["id"]))
        back.append((item, line, value, seen))
    posting = [ln for _, _, _, seen in back for ln in _lines(seen["ledger_lines"])] + _lines(out["ledger_lines"])
    if posting:
        ledger.check_post(ctx, when, UNBUILD_VOUCHER, None, posting)
    return UnbuildPlan(build, kit, wh, qty, when, out, [(i, ln, v) for i, ln, v, _ in back], posting, sorted(rows))


def preview_unbuild(ctx: Ctx, inp: UnbuildKit) -> Preview:
    plan = plan_unbuild(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("unbuild_title"))
    sh.line(say("date"), _day(plan.date))
    sh.line(say("kit"), say("unbuild_line", qty=fmt_qty(plan.qty), unit=plan.kit["unit"], item=plan.kit["name"],
                            warehouse=plan.warehouse["name"], built=fmt_qty(Decimal(plan.build["qty"])),
                            number=plan.build["number"]))
    _rows(sh, plan.out.get("card_rows"))
    for item, line, value in plan.back:
        sh.line(item["name"], say("back", qty=line["qty"], unit=item["unit"], value=sh.amount(value),
                                  currency=ctx.currency))
    cost = Decimal(plan.out["cost"])
    sh.line(say("kit_value"), say("kit_out", value=sh.amount(cost), currency=ctx.currency,
                                  number=plan.build["number"]))
    _book(ctx, sh, plan.posting)
    if inp.date is None:
        iso = plan.date.isoformat()
        sh.filled("date", iso, "today", say("today", iso=iso))
    card = sh.card()
    return Preview(card, _token(card, plan.read_set), needs=ApprovalNeeds(amount=quantize(cost, ctx.currency)))


def read_set_unbuild(ctx: Ctx, inp: UnbuildKit) -> list[tuple[str, str]]:
    return plan_unbuild(ctx, inp).read_set


def commit_unbuild(ctx: Ctx, inp: UnbuildKit, key: str) -> Result:
    plan = plan_unbuild(ctx, inp)
    build = plan.build
    voucher = new_id()
    number = _kit_number(ctx, plan.date)
    stamp = {"voucher_type": UNBUILD_VOUCHER, "voucher": voucher, "posting_date": plan.date.isoformat()}
    out = _stock(ctx, "return_out", {**stamp, "original": {"voucher": build["id"], "line": build["kit_line_no"]},
                                     "qty": fmt_qty(plan.qty)})
    cost = Decimal(out["cost"])
    _, before = unbuilt(ctx, build["id"])
    components = json.loads(build["components"])
    values = shares([Decimal(c["cost"]) for c in components], before, cost, ctx.currency)
    debits = []
    for (_, line, _), value in zip(plan.back, values):
        got = _stock(ctx, "receive_at_value", {**stamp, "line": {**line, "value": format(value, "f")}})
        debits += _lines(got["ledger_lines"])
    posting = debits + _lines(out["ledger_lines"])
    posted = ledger.post(ctx, plan.date, UNBUILD_VOUCHER, voucher, posting, operation_key=key) if posting else None
    ctx.conn.execute(t.kit_unbuild.insert().values(
        id=voucher, company_id=ctx.company_id, number=number, build_id=build["id"], qty=fmt_qty(plan.qty),
        value=format(cost, "f"), posting_id=None if posted is None else posted.posting_id,
        posting_date=plan.date, created_at=now()))
    sh = Shown(ctx.currency)
    value = sh.amount(cost, "value", number)
    return Result(say("unbuilt", qty=fmt_qty(plan.qty), unit=plan.kit["unit"], item=plan.kit["name"],
                      build=build["number"], value=value, currency=ctx.currency, number=number, day=_day(plan.date)),
                  {"voucher_type": UNBUILD_VOUCHER, "voucher_id": voucher, "number": number,
                   "posting_date": plan.date.isoformat(), "value": format(cost, "f"), "build": build["number"]},
                  [value], sh.amounts)


# ---------------------------------------------------------------- the reads

class ListBoms(Input):
    pass


class GetBom(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200,
                             description="The finished item whose latest bill of materials to show.")
    revision: str | None = Field(default=None, min_length=1, max_length=36,
                                 description="A bill of materials revision's id, to show that revision.")


def run_list_boms(ctx: Ctx, inp: ListBoms) -> Result:
    r = t.revision
    latest = select(r.c.finished_item_id, func.max(r.c.rev_no).label("rev_no")).where(
        r.c.company_id == ctx.company_id).group_by(r.c.finished_item_id).subquery()
    revs = [dict(x) for x in ctx.conn.execute(select(r).join(latest, (latest.c.finished_item_id == r.c.finished_item_id)
                                                             & (latest.c.rev_no == r.c.rev_no)).where(
        r.c.company_id == ctx.company_id)).mappings()]
    if not revs:
        return Result(say("no_boms"), {"count": 0, "boms": []})
    names = item_names(ctx, [x["finished_item_id"] for x in revs])
    whs = {w["warehouse"]: w["name"] for w in _stock(ctx, "stock_on_hand", {"item": revs[0]["finished_item_id"]})[
        "warehouses"]}
    revs.sort(key=lambda x: names[x["finished_item_id"]])
    boms, text = [], []
    for n, x in enumerate(revs, 1):
        count = len(revision_lines(ctx, x["id"]))
        boms.append({"number": n, "item": names[x["finished_item_id"]], "warehouse": whs.get(x["warehouse_id"]),
                     "revision": x["rev_no"], "revision_id": x["id"], "lines": count})
        text.append(say("bom_row", n=n, item=names[x["finished_item_id"]], rev_no=x["rev_no"], lines=count,
                        word="line" if count == 1 else "lines", warehouse=whs.get(x["warehouse_id"])))
    return Result("\n".join([say("boms", count=len(revs)), *text]), {"count": len(revs), "boms": boms})


def run_get_bom(ctx: Ctx, inp: GetBom) -> Result:
    if inp.revision is not None:
        rev = ctx.conn.execute(select(t.revision).where(t.revision.c.company_id == ctx.company_id,
                                                        t.revision.c.id == inp.revision.strip())).mappings().first()
        if rev is None:
            return Result(say("no_revision", revision=inp.revision.strip()), {"found": False})
    elif inp.item is not None:
        item = _item(ctx, inp.item)
        rev = None if item is None else latest_revision(ctx, item["id"])
        if rev is None:
            name = item["name"] if item else inp.item.strip()
            return Result(say("no_item_bom", item=name), {"found": False, "item": name})
    else:
        return Result(say("ask_bom"), {"found": False})
    rev = dict(rev)
    newest = latest_revision(ctx, rev["finished_item_id"])
    lines = revision_lines(ctx, rev["id"])
    names = item_names(ctx, [rev["finished_item_id"], *(x["component_item_id"] for x in lines)])
    kit = dict(ctx.conn.execute(select(m.item).where(m.item.c.id == rev["finished_item_id"])).mappings().one())
    wh = _warehouse_row(ctx, kit, rev["warehouse_id"])
    is_latest = newest["id"] == rev["id"]
    parts = [{"component": names[x["component_item_id"]], "qty": x["qty"]} for x in lines]
    text = [say("bom_head", item=kit["name"], rev_no=rev["rev_no"], latest=newest["rev_no"],
                state=say("latest") if is_latest else say("not_latest"), warehouse=wh["name"], unit=kit["unit"]),
            *(say("bom_part", component=p["component"], qty=p["qty"]) for p in parts)]
    return Result("\n".join(text), {"found": True, "item": kit["name"], "warehouse": wh["name"],
                                    "revision": rev["rev_no"], "revision_id": rev["id"],
                                    "latest_revision": newest["rev_no"], "latest": is_latest, "lines": parts})


BUILD_CONTRACT = WriteContract(
    BUILD, "manufacturing", "write",
    "Build kits from their components by the kit's bill of materials, at the components' book cost.",
    BuildKit, preview=preview_build, commit=commit_build, find_by_operation_key=lambda ctx, key: _committed(
        ctx, key, BUILD), read_set=read_set_build, amounts=("value",), moves_money=True,
    policy_class="routine")
UNBUILD_CONTRACT = WriteContract(
    UNBUILD, "manufacturing", "write",
    "Unbuild kits of one kit build back into their components, at that build's own cost.",
    UnbuildKit, preview=preview_unbuild, commit=commit_unbuild, find_by_operation_key=lambda ctx, key: _committed(
        ctx, key, UNBUILD), read_set=read_set_unbuild, amounts=("value",), moves_money=True,
    policy_class="routine")
LIST_BOMS = Contract("list_boms", "manufacturing", "read",
                     "List the bills of materials: each finished item's latest revision.", ListBoms, run=run_list_boms)
GET_BOM = Contract("get_bom", "manufacturing", "read",
                   "Show one bill of materials: a finished item's latest revision, or a revision by its id.", GetBom,
                   run=run_get_bom)

CONTRACTS = [LIST_BOMS, GET_BOM, BUILD_CONTRACT, UNBUILD_CONTRACT]
