"""Work orders: make an order for finished goods from a bill of materials revision or from lines given by hand,
release it, complete it in parts, close it, or cancel it with every completion reversed.

An order's lines are written when it is made: the pinned revision's lines (a revision never changes), or the lines
given by hand. Release freezes them as what each finished unit consumes; a draft order cannot be completed.

Release also freezes the operations of the order's revision: each one's mode, rate, account, minutes and planned cost
(the operation cost module). A rate or an account changed afterwards leaves the released order alone.

Each completion is one card with one posting under `mfg_completion`. It consumes its own components through stock's
consume service, for its good and its scrapped units, at their book cost, and receives the good units through
stock's receive-at-value service at exactly that consumed total plus the operations' share for its good units, so
the finished value equals the components' cost and the share to the cent. The posting holds the inventory lines and
one credit to each operation's frozen account; no cost of goods sold, and never an issue. Scrapped units carry no
value of their own: the good units take the whole cost and the whole share. A completion may not take the good
units past what is still open on the order; scrapped units do not count toward it.

Close ends a released order with nothing more posted, even short of its quantity. Cancel reverses each completion,
newest first, in one commit: stock's reverse-consumed service reverses its stock entries and the ledger reverses its
posting, share lines and all, so nothing stays absorbed. A completion whose goods have moved since is refused in
stock's own words, and nothing is reversed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.dates import display_day
from erpclaw_core.money import fmt_qty, quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from erpclaw_manufacturing import tables as t
from erpclaw_manufacturing.contracts.bom import (item_id, latest_revision, revision_lines, say as bom_say,
                                                 warehouse_id)
from erpclaw_manufacturing.contracts.kit import (KitPart, _book, _in_unit, _item, _lines, _rows, _stock, _token,
                                                 _warehouse_row)
from erpclaw_manufacturing.operation_cost import (Frozen, Logged, Share, absorb, freeze, frozen, give_back, log_totals,
                                                  money, share_lines, shares, time_logs, to_freeze)
from erpclaw_manufacturing.work_order_cost import (ZERO, Progress, component_need, consumed_cost, finished_value,
                                                   progress)

CREATE, RELEASE, COMPLETE, CLOSE, CANCEL = ("create_work_order", "release_work_order", "complete_work_order",
                                            "close_work_order", "cancel_work_order")
VOUCHER = "mfg_completion"
REVERSAL = f"{VOUCHER}:reversal"
QTY_TEXT = re.compile(r"^(0|[1-9][0-9]*)(?:\.([0-9]+))?$")
QTY_DIGITS, QTY_PLACES = 14, 4  # stock's own bounds for a quantity
LANGUAGE = "en"
TEXT = {"en": {
    "unknown_item": "No item named {item}.",
    "no_lines": "Add at least one line.",
    "closed": "Work order {number} is closed; it cannot be completed.",
    "cancelled": "Work order {number} is cancelled; it cannot be completed.",
    "not_released": "Work order {number} is not released; release it first.",
    "too_many": "Only {left} good units can still be completed on work order {number}.",
    "unknown_order": "I can't find work order '{order}'.",
    "already_released": "Work order {number} is already released.",
    "already_closed": "Work order {number} is already closed.",
    "already_cancelled": "Work order {number} is already cancelled.",
    "no_revision": "{item} has no bill of materials revision {rev_no}.",
    "both": "Give a bill of materials revision or the lines by hand, not both.",
    "where": "Name the warehouse {item} is made in.",
    "not_part": "{component} is not a component of work order {number}.",
    "create_title": "Make a work order", "release_title": "Release a work order",
    "complete_title": "Complete a work order", "close_title": "Close a work order",
    "cancel_title": "Cancel a work order",
    "date": "Date", "reversal_date": "Reversal date", "order": "Work order", "finished": "Finished item",
    "bom": "Bill of materials", "revision": "revision {rev_no}", "by_hand": "lines given by hand",
    "makes": "{qty} {unit} of {item} into {warehouse}",
    "order_line": "{number}: {qty} {unit} of {item} into {warehouse}",
    "per_unit": "{total} {unit} for the order, {per} per {item}",
    "good": "Good units", "scrapped": "Scrapped units", "scrap_value": "{qty} {unit}, with no value of their own",
    "units": "{qty} {unit}", "still": "Still to complete", "still_value": "{left} of {ordered} ordered",
    "component": "{qty} {unit} at book cost {cost} {currency}",
    "finished_value": "Finished value", "finished_cost": "{value} {currency}, the components' cost",
    "finished_with_operations": "{value} {currency}: the components' {material} {currency} and the operations' "
                                "{share} {currency}",
    "operation": "Operation", "once": " once per order",
    "operation_frozen": "{sequence}. {operation} on {center}: {minutes} minutes{once} at {rate} {currency} an hour, "
                        "{planned} {currency} planned for the order, {mode}",
    "operation_cost": "Operation cost",
    "operation_cost_value": "{planned} {currency} for the order, taken into the finished goods as they are completed",
    "mixed_operation_cost": "{planned} {currency} planned for the order. Actual operations use logged cost.",
    "operation_share": "{sequence}. {operation} on {center}: {share} {currency}, its share of {planned} {currency} for "
                       "the order",
    "actual_share": "{sequence}. {operation} on {center}: {share} {currency}, from {units} of {left} logged "
                    "good units still available",
    "completed": "Completed", "completed_value": "{good} good, {scrapped} scrapped",
    "left": "Left unmade",
    "completion": "Completion {n}", "completion_value": "{qty} {unit} of {item} at {value} {currency}, dated {day}",
    "reversed": "Value reversed", "reversed_value": "{value} {currency}",
    "create_book": "Making a work order moves no stock and posts nothing.",
    "release_book": "Releasing a work order moves no stock and posts nothing.",
    "close_book": "Closing a work order moves no stock and posts nothing.",
    "cancel_nothing": "Nothing was completed on this work order, so nothing posts.",
    "no_posting_book": "The goods cost nothing at book cost; stock moves, but nothing posts to the ledger.",
    "made": "Made work order {number}: {qty} {unit} of {item} into {warehouse}, from {bom}, dated {day}.",
    "released": "Released work order {number}: {qty} {unit} of {item}.",
    "done": "Completed {good} {unit} of {item} on work order {number} at {value} {currency}{scrap}, dated {day}.",
    "done_scrap": ", with {qty} {unit} scrapped",
    "closed_done": "Closed work order {number}: {good} of the {ordered} {unit} of {item} made.",
    "cancelled_none": "Cancelled work order {number}; nothing was completed, so nothing posts.",
    "cancelled_done": "Cancelled work order {number}: {count} {word} reversed at {value} {currency}, dated {day}.",
    "today": "{iso}: you did not send date, so today is used.",
    "completion_day": "{iso}: you did not send date. A completion of {number} is dated after today, so its undo "
                      "takes the same day.",
}}
NO_DATE = {"release": "releasing a work order posts nothing.", "close": "closing a work order posts nothing.",
           "cancel": "cancelling a work order with nothing completed posts nothing."}


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


def quantity(said: str | None, field: str, *, zero: bool = False) -> Decimal:
    """A quantity read from its text alone, in stock's shape and words: plain digits with an optional point, at most
    fourteen whole digits and four places, more than zero (or zero, for scrapped units)."""
    text = (said or "").strip()

    def refuse(why: str) -> Refusal:
        return Refusal(f"The {field} {said} {why}.", "bad_quantity", field=field, value=said)

    match = QTY_TEXT.match(text)
    if match is None:
        raise refuse("is not a plain positive number")
    whole, places = match.group(1), (match.group(2) or "").rstrip("0")
    if len(whole) > QTY_DIGITS:
        raise refuse(f"has more than {QTY_DIGITS} whole digits")
    if len(places) > QTY_PLACES:
        raise refuse(f"has more than {QTY_PLACES} decimal places")
    qty = Decimal(f"{whole}.{places}" if places else whole)
    if qty <= 0 and not zero:
        raise refuse("must be more than zero")
    return qty


def _stocked(ctx: Ctx, item: dict, warehouse: str | None = None) -> dict:
    """Stock's answer for an item kept in stock (and the warehouse, when named): stock refuses an item it does not
    keep and a warehouse the company does not have, in its own words."""
    args = {"item": item["id"]} if warehouse is None else {"item": item["id"], "warehouse": warehouse}
    return _stock(ctx, "stock_on_hand", args)


def _known_item(ctx: Ctx, said: str) -> dict:
    found = _item(ctx, said)
    if found is None:
        raise Refusal(say("unknown_item", item=said.strip()), "unknown_item", item=said.strip())
    return found


def _item_row(ctx: Ctx, item: str) -> dict:
    return dict(ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id,
                                                      m.item.c.id == item)).mappings().one())


def _date_filled(sh: Shown, inp, when: dt.date) -> None:
    if inp.date is None:
        iso = when.isoformat()
        sh.filled("date", iso, "today", say("today", iso=iso))


# ---------------------------------------------------------------- the order as stored

@dataclass
class Order:
    row: dict
    item: dict
    warehouse: dict
    lines: list[dict]
    rev_no: int | None

    @property
    def number(self) -> str:
        return self.row["number"]

    @property
    def qty(self) -> Decimal:
        return Decimal(self.row["qty"])

    def makes(self) -> str:
        return say("order_line", number=self.number, qty=fmt_qty(self.qty), unit=self.item["unit"],
                   item=self.item["name"], warehouse=self.warehouse["name"])

    def bom(self) -> str:
        return say("by_hand") if self.rev_no is None else say("revision", rev_no=self.rev_no)

    @property
    def read_set(self) -> set[tuple[str, str]]:
        return {("company", self.row["company_id"]), ("mfg_work_order", self.row["id"]), ("item", self.item["id"]),
                *(("mfg_work_order_line", ln["id"]) for ln in self.lines),
                *(("item", ln["component_item_id"]) for ln in self.lines)}


def order_row(ctx: Ctx, said: str) -> dict | None:
    """The order a text names: its number in its issued (upper-case) form, else its id."""
    text = said.strip()
    w = t.work_order
    row = ctx.conn.execute(select(w).where(w.c.company_id == ctx.company_id, w.c.number == text.upper())
                           ).mappings().first()
    if row is None:
        row = ctx.conn.execute(select(w).where(w.c.company_id == ctx.company_id, w.c.id == text)).mappings().first()
    return None if row is None else dict(row)


def order_lines(ctx: Ctx, order_id: str) -> list[dict]:
    w = t.work_order_line
    return [dict(r) for r in ctx.conn.execute(select(w).where(
        w.c.company_id == ctx.company_id, w.c.order_id == order_id).order_by(w.c.line_no)).mappings()]


def load_order(ctx: Ctx, row: dict) -> Order:
    item = _item_row(ctx, row["finished_item_id"])
    rev_no = None
    if row["rev_id"] is not None:
        rev_no = ctx.conn.execute(select(t.revision.c.rev_no).where(t.revision.c.id == row["rev_id"])).scalar_one()
    return Order(row, item, _warehouse_row(ctx, item, row["warehouse_id"]), order_lines(ctx, row["id"]), rev_no)


def find_order(ctx: Ctx, said: str) -> Order:
    row = order_row(ctx, said)
    if row is None:
        raise Refusal(say("unknown_order", order=said.strip()), "order_unknown", order=said.strip())
    return load_order(ctx, row)


def _component_rows(sh: Shown, order: Order, items: dict[str, dict]) -> None:
    for ln in order.lines:
        item = items[ln["component_item_id"]]
        sh.line(item["name"], say("per_unit", per=ln["qty"], unit=item["unit"], item=order.item["name"],
                                  total=fmt_qty(component_need(ln["qty"], order.qty))))


def _set_status(ctx: Ctx, order: Order, before: tuple[str, ...], after: str) -> None:
    w = t.work_order
    done = ctx.conn.execute(w.update().where(w.c.company_id == ctx.company_id, w.c.id == order.row["id"],
                                             w.c.status.in_(before)).values(status=after))
    if done.rowcount != 1:  # the card's read set holds the row, so its state cannot have moved under the approval
        raise RuntimeError(f"work order {order.number} was not {' or '.join(before)}")


# ---------------------------------------------------------------- create_work_order

class OrderLine(Input):
    component: str = Field(min_length=1, max_length=200, description="A component of one finished unit.")
    qty: str = Field(min_length=1, max_length=40, description="How much of the component one finished unit takes.")


class CreateWorkOrder(Input):
    item: str = Field(min_length=1, max_length=200, description="The finished item to make: a stock item.")
    quantity: str = Field(min_length=1, max_length=40, description="How many finished units to make.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="Where the goods are made; leave out for the bill of materials' "
                                              "warehouse.")
    rev_no: int | None = Field(default=None, ge=1, description="The bill of materials revision to make it from, "
                                                               "only if the owner named one; leave out for the "
                                                               "latest.")
    lines: list[OrderLine] = Field(default_factory=list, max_length=20,
                                   description="The components of one finished unit, only when the owner gives "
                                               "them by hand instead of a bill of materials.")
    date: dt.date | None = None


@dataclass
class CreatePlan:
    item: dict
    qty: Decimal
    warehouse: dict
    rev: dict | None
    parts: list[tuple[dict, str]]  # each component's item and its quantity for one unit
    date: dt.date
    read_set: list[tuple[str, str]] = field(default_factory=list)


def _revision(ctx: Ctx, item: dict, rev_no: int | None) -> dict | None:
    if rev_no is None:
        rev = latest_revision(ctx, item["id"])
    else:
        rev = ctx.conn.execute(select(t.revision).where(
            t.revision.c.company_id == ctx.company_id, t.revision.c.finished_item_id == item["id"],
            t.revision.c.rev_no == rev_no)).mappings().first()
        if rev is None:
            raise Refusal(say("no_revision", item=item["name"], rev_no=rev_no), "invalid_field", field="rev_no")
    return None if rev is None else dict(rev)


def _hand_parts(ctx: Ctx, item: dict, lines: list[OrderLine]) -> list[tuple[dict, str]]:
    parts = []
    for said in lines:
        part = _known_item(ctx, said.component)
        per = quantity(said.qty, "qty")
        _stocked(ctx, part)
        parts.append((part, fmt_qty(per)))
    if any(part["id"] == item["id"] for part, _ in parts):
        raise Refusal(bom_say("self"), "mfg_self_component")
    if len({part["id"] for part, _ in parts}) != len(parts):
        raise Refusal(bom_say("duplicate"), "mfg_duplicate_component")
    return parts


def plan_create(ctx: Ctx, inp: CreateWorkOrder) -> CreatePlan:
    """The order as it would be made, checked and written nowhere: the finished item (a stock item), the quantity,
    the pinned revision or the lines by hand, each component (a stock item) and the warehouse."""
    item = _known_item(ctx, inp.item)
    _stocked(ctx, item)
    qty = quantity(inp.quantity, "quantity")
    if inp.lines and inp.rev_no is not None:
        raise Refusal(say("both"), "invalid_field", field="lines")
    rev = None if inp.lines else _revision(ctx, item, inp.rev_no)
    if rev is None and not inp.lines:
        raise Refusal(say("no_lines"), "mfg_no_lines")
    if rev is not None:
        parts = [(_item_row(ctx, ln["component_item_id"]), ln["qty"]) for ln in revision_lines(ctx, rev["id"])]
    else:
        parts = _hand_parts(ctx, item, inp.lines)
    said = inp.warehouse if inp.warehouse is not None else (rev["warehouse_id"] if rev is not None else None)
    if said is None:
        raise Refusal(say("where", item=item["name"]), "invalid_field", field="warehouse")
    found = _stocked(ctx, item, warehouse_id(ctx, item["id"], said))["warehouses"][0]
    wh = {"id": found["warehouse"], "name": found["name"]}
    rows = {("company", ctx.company_id), ("item", item["id"]), *(("item", part["id"]) for part, _ in parts)}
    if rev is not None:
        rows |= {("mfg_bom_rev", rev["id"]), *(("mfg_bom_line", ln["id"]) for ln in revision_lines(ctx, rev["id"]))}
    return CreatePlan(item, qty, wh, rev, parts, inp.date or ctx.today, sorted(rows))


def preview_create(ctx: Ctx, inp: CreateWorkOrder) -> Preview:
    plan = plan_create(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("create_title"))
    sh.line(say("date"), display_day(plan.date))
    sh.line(say("finished"), say("makes", qty=fmt_qty(plan.qty), unit=plan.item["unit"], item=plan.item["name"],
                                 warehouse=plan.warehouse["name"]))
    sh.line(say("bom"), say("by_hand") if plan.rev is None else say("revision", rev_no=plan.rev["rev_no"]))
    for part, per in plan.parts:
        sh.line(part["name"], say("per_unit", per=per, unit=part["unit"], item=plan.item["name"],
                                  total=fmt_qty(component_need(per, plan.qty))))
    sh.book(say("create_book"))
    _date_filled(sh, inp, plan.date)
    card = sh.card()
    return Preview(card, _token(card, plan.read_set))


def read_set_create(ctx: Ctx, inp: CreateWorkOrder) -> list[tuple[str, str]]:
    return plan_create(ctx, inp).read_set


def commit_create(ctx: Ctx, inp: CreateWorkOrder, key: str) -> Result:
    plan = plan_create(ctx, inp)
    order_id = new_id()
    number = next_number(ctx, "WO", plan.date)
    ctx.conn.execute(t.work_order.insert().values(
        id=order_id, company_id=ctx.company_id, number=number, finished_item_id=plan.item["id"],
        warehouse_id=plan.warehouse["id"], qty=fmt_qty(plan.qty), rev_id=None if plan.rev is None else plan.rev["id"],
        status="draft", order_date=plan.date, created_at=now()))
    for n, (part, per) in enumerate(plan.parts, 1):
        ctx.conn.execute(t.work_order_line.insert().values(
            id=new_id(), company_id=ctx.company_id, order_id=order_id, line_no=n, component_item_id=part["id"],
            qty=per))
    bom = say("by_hand") if plan.rev is None else say("revision", rev_no=plan.rev["rev_no"])
    return Result(say("made", number=number, qty=fmt_qty(plan.qty), unit=plan.item["unit"], item=plan.item["name"],
                      warehouse=plan.warehouse["name"], bom=bom, day=display_day(plan.date)),
                  {"number": number, "order_id": order_id, "item": plan.item["name"],
                   "warehouse": plan.warehouse["name"], "quantity": fmt_qty(plan.qty),
                   "rev_no": None if plan.rev is None else plan.rev["rev_no"], "status": "draft",
                   "order_date": plan.date.isoformat()})


# ---------------------------------------------------------------- release_work_order

class OrderRef(Input):
    order: str = Field(min_length=1, max_length=40, description="The work order, by its number (WO-...).")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ReleaseWorkOrder(OrderRef):
    pass


def plan_release(ctx: Ctx, inp: ReleaseWorkOrder) -> Order:
    order = find_order(ctx, inp.order)
    status = order.row["status"]
    if status != "draft":
        raise Refusal(say(f"already_{status}", number=order.number), f"already_{status}", number=order.number)
    return order


def _release_rows(order: Order, operations: list[Frozen]) -> list[tuple[str, str]]:
    """The order's rows, and each operation's revision line, work center and account: a rate or an account changed
    between the card and its approval makes the card stale, so the figures frozen are the figures shown."""
    return sorted(order.read_set | {row for op in operations for row in op.read_rows})


def _frozen_rows(ctx: Ctx, sh: Shown, operations: list[Frozen]) -> None:
    for op in operations:
        sh.line(say("operation"), say(
            "operation_frozen", sequence=op.sequence, operation=op.operation, center=op.work_center,
            minutes=fmt_qty(op.minutes), once=say("once") if op.fixed_time else "", rate=sh.amount(op.hour_rate),
            planned=sh.amount(op.planned), currency=ctx.currency, mode=op.mode))
    if operations:
        planned = sum((op.planned for op in operations), ZERO)
        description = "mixed_operation_cost" if any(op.mode == "actual" for op in operations) else "operation_cost_value"
        sh.line(say("operation_cost"), say(description, planned=sh.amount(planned), currency=ctx.currency))


def preview_release(ctx: Ctx, inp: ReleaseWorkOrder) -> Preview:
    order = plan_release(ctx, inp)
    operations = to_freeze(ctx, order.row)
    items = {ln["component_item_id"]: _item_row(ctx, ln["component_item_id"]) for ln in order.lines}
    sh = Shown(ctx.currency)
    sh.title(say("release_title"))
    sh.line(say("order"), order.makes())
    sh.line(say("bom"), order.bom())
    _component_rows(sh, order, items)
    _frozen_rows(ctx, sh, operations)
    sh.book(say("release_book"))
    card = sh.card()
    return Preview(card, _token(card, _release_rows(order, operations)))


def read_set_release(ctx: Ctx, inp: ReleaseWorkOrder) -> list[tuple[str, str]]:
    order = plan_release(ctx, inp)
    return _release_rows(order, to_freeze(ctx, order.row))


def commit_release(ctx: Ctx, inp: ReleaseWorkOrder, key: str) -> Result:
    order = plan_release(ctx, inp)
    operations = to_freeze(ctx, order.row)
    _set_status(ctx, order, ("draft",), "released")
    freeze(ctx, order.row["id"], operations)
    data = {"number": order.number, "status": "released"}
    if operations:
        cur = ctx.currency
        data["operations"] = [
            {"operation": op.operation, "work_center": op.work_center, "hour_rate": money(op.hour_rate, cur),
             "account": op.account, "minutes": fmt_qty(op.minutes), "fixed_time": op.fixed_time,
             "planned_cost": money(op.planned, cur), "mode": op.mode} for op in operations]
        data["operation_cost"] = money(sum((op.planned for op in operations), ZERO), cur)
    return Result(say("released", number=order.number, qty=fmt_qty(order.qty), unit=order.item["unit"],
                      item=order.item["name"]), data)


# ---------------------------------------------------------------- complete_work_order

class CompleteWorkOrder(Input):
    order: str = Field(min_length=1, max_length=40, description="The work order, by its number (WO-...).")
    good: str = Field(min_length=1, max_length=40, description="How many good finished units this completion makes.")
    scrapped: str | None = Field(default=None, min_length=1, max_length=40,
                                 description="How many finished units were scrapped in this completion, only if "
                                             "the owner said so.")
    date: dt.date | None = None
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="The lot the finished goods go into, only if the owner named one.")
    expiry: dt.date | None = Field(default=None, description="The expiry date of the finished goods' lot, if it has "
                                                             "one.")
    serial: str | None = Field(default=None, min_length=1, max_length=60,
                               description="The serial number of a single finished unit.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The bin the finished goods are put away into, only if the owner named one.")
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
        return consumed_cost(self.preview["lines"])


@dataclass
class CompletionPlan:
    order: Order
    done: Progress
    good: Decimal
    scrapped: Decimal
    date: dt.date
    parts: list[Part]
    total: Decimal
    receive: dict  # the finished goods' receipt line
    received: dict  # the receipt's preview
    posting: list[ledger.Line]
    read_set: list[tuple[str, str]]
    material: Decimal  # the components' consumed cost, as the previews give it
    operations: list[Frozen]
    shares: list[Share]
    logged: dict[str, Logged]

    @property
    def left(self) -> Decimal:
        return self.order.qty - self.done.good - self.good

    @property
    def share(self) -> Decimal:
        return sum((s.cost for s in self.shares), ZERO)


def _open_for_completion(order: Order) -> None:
    status, number = order.row["status"], order.number
    if status == "draft":
        raise Refusal(say("not_released", number=number), "mfg_not_released", number=number)
    if status == "closed":
        raise Refusal(say("closed", number=number), "mfg_order_closed", number=number)
    if status == "cancelled":
        raise Refusal(say("cancelled", number=number), "mfg_order_cancelled", number=number)


def plan_complete(ctx: Ctx, inp: CompleteWorkOrder) -> CompletionPlan:
    """The whole completion, checked and valued by stock's previews, writing nothing: the order open and released,
    the good units within what is still open, each component's consume line and cost for the good and scrapped
    units, the good units' receipt at their total, the posting and the read set."""
    order = find_order(ctx, inp.order)
    _open_for_completion(order)
    good = quantity(inp.good, "good")
    scrapped = ZERO if inp.scrapped is None else quantity(inp.scrapped, "scrapped", zero=True)
    done = progress(ctx, order.row["id"])
    left = order.qty - done.good
    if good > left:
        raise Refusal(say("too_many", left=fmt_qty(left), number=order.number), "mfg_too_many_good",
                      left=fmt_qty(left), number=order.number)
    when = inp.date or ctx.today
    details = {}
    for n, said in enumerate(inp.components):
        found = item_id(ctx, said.component)
        if found not in {ln["component_item_id"] for ln in order.lines}:
            text = say("not_part", component=said.component, number=order.number)
            raise Refusal(f"components.{n}.component: {text}", "invalid_field", field=f"components.{n}.component")
        details[found] = said
    stamp = {"voucher_type": VOUCHER, "voucher": "card", "posting_date": when.isoformat()}
    parts = []
    for ln in order.lines:
        item = _item_row(ctx, ln["component_item_id"])
        need = component_need(ln["qty"], good + scrapped)
        said = details.get(item["id"])
        unit = (said.unit or "").strip() or None if said else None
        line = {"item": item["id"], "warehouse": order.warehouse["id"],
                "qty": _in_unit(ctx, item, need, unit) if unit else fmt_qty(need),
                "lot": said.lot if said else None, "serial": said.serial if said else None, "unit": unit,
                "bin": said.bin if said else None}
        part = Part(item, need, line)
        part.preview = _stock(ctx, "preview_consume", {**stamp, "lines": [line]})
        parts.append(part)
    material = finished_value([p.cost for p in parts])
    operations = frozen(ctx, order.row["id"])
    logs = time_logs(ctx, order.row["id"])
    logged = log_totals(logs)
    taken = shares(operations, logged, good, done.good + good, order.qty, ctx.currency)
    costs = [s.cost for s in taken]
    total = material + sum(costs, ZERO)
    receive = {"item": order.item["id"], "warehouse": order.warehouse["id"], "qty": fmt_qty(good),
               "value": format(total, "f"), "lot": inp.lot, "serial": inp.serial,
               "expiry": inp.expiry.isoformat() if inp.expiry else None, "bin": inp.bin}
    received = _stock(ctx, "preview_receive_at_value", {**stamp, "line": receive})
    posting = (_lines(received["ledger_lines"]) + [ln for p in parts for ln in _lines(p.preview["ledger_lines"])]
               + share_lines(operations, costs))
    if posting:
        ledger.check_post(ctx, when, VOUCHER, None, posting)
    rows = {*order.read_set, *(tuple(r) for p in parts for r in p.preview["read_set"]),
            *(tuple(r) for r in received["read_set"]), *(row for op in operations for row in op.read_rows),
            *(("mfg_work_order_completion", r["id"]) for r in done.completions),
            *(("mfg_time_log", r["id"]) for r in logs)}
    return CompletionPlan(order, done, good, scrapped, when, parts, total, receive, received, posting, sorted(rows),
                          material, operations, taken, logged)


def preview_complete(ctx: Ctx, inp: CompleteWorkOrder) -> Preview:
    plan = plan_complete(ctx, inp)
    unit = plan.order.item["unit"]
    sh = Shown(ctx.currency)
    sh.title(say("complete_title"))
    sh.line(say("date"), display_day(plan.date))
    sh.line(say("order"), plan.order.makes())
    sh.line(say("good"), say("units", qty=fmt_qty(plan.good), unit=unit))
    if plan.scrapped:
        sh.line(say("scrapped"), say("scrap_value", qty=fmt_qty(plan.scrapped), unit=unit))
    sh.line(say("still"), say("still_value", left=fmt_qty(plan.left), ordered=fmt_qty(plan.order.qty)))
    for part in plan.parts:
        sh.line(part.item["name"], say("component", qty=fmt_qty(part.qty), unit=part.item["unit"],
                                       cost=sh.amount(part.cost), currency=ctx.currency))
        for line in part.preview["lines"]:
            _rows(sh, line.get("card_rows"))
    _rows(sh, plan.received["line"].get("card_rows"))
    for said in plan.received.get("warnings", []):
        sh.warning(said)
    for op, share in zip(plan.operations, plan.shares):
        values = dict(sequence=op.sequence, operation=op.operation, center=op.work_center,
                      share=sh.amount(share.cost), currency=ctx.currency)
        if op.mode == "actual":
            left = plan.logged.get(op.id, Logged()).good - op.absorbed_units
            text = say("actual_share", **values, units=sh.quantity(fmt_qty(share.units)), left=sh.quantity(fmt_qty(left)))
        else:
            text = say("operation_share", **values, planned=sh.amount(op.planned))
        sh.line(say("operation"), text)
    if plan.operations:
        sh.line(say("finished_value"), say("finished_with_operations", value=sh.amount(plan.total),
                                           material=sh.amount(plan.material), share=sh.amount(plan.share),
                                           currency=ctx.currency))
    else:
        sh.line(say("finished_value"), say("finished_cost", value=sh.amount(plan.total), currency=ctx.currency))
    _book(ctx, sh, plan.posting)
    _date_filled(sh, inp, plan.date)
    card = sh.card()
    return Preview(card, _token(card, plan.read_set), needs=ApprovalNeeds(amount=quantize(plan.total, ctx.currency)))


def read_set_complete(ctx: Ctx, inp: CompleteWorkOrder) -> list[tuple[str, str]]:
    return plan_complete(ctx, inp).read_set


def commit_complete(ctx: Ctx, inp: CompleteWorkOrder, key: str) -> Result:
    plan = plan_complete(ctx, inp)
    order = plan.order
    voucher = new_id()
    stamp = {"voucher_type": VOUCHER, "voucher": voucher, "posting_date": plan.date.isoformat()}
    credits, costs = [], []
    for part in plan.parts:  # each component consumed on its own, at the cost stock gives it now
        out = _stock(ctx, "consume", {**stamp, "lines": [part.consume]})
        credits += _lines(out["ledger_lines"])
        costs.append(consumed_cost(out["lines"]))
    total = finished_value(costs) + plan.share  # the share comes from the frozen rows, as the card showed it
    got = _stock(ctx, "receive_at_value", {**stamp, "line": {**plan.receive, "value": format(total, "f")}})
    posting = _lines(got["ledger_lines"]) + credits + share_lines(plan.operations, [s.cost for s in plan.shares])
    posted = ledger.post(ctx, plan.date, VOUCHER, voucher, posting, operation_key=key) if posting else None
    absorb(ctx, plan.operations, plan.shares)
    components = [{"item": part.item["id"], "qty": fmt_qty(part.qty), "cost": format(cost, "f"),
                   "lot": part.consume["lot"]} for part, cost in zip(plan.parts, costs)]
    n = len(plan.done.completions) + 1
    # A completion takes a single lot and at most one serial, so its receipt has one stock entry.
    [marks] = _stock(ctx, "entry_marks", {"entry_ids": got["entry_ids"]})["entries"]
    lot, serial = marks.get("lot"), marks.get("serial")
    ctx.conn.execute(t.work_order_completion.insert().values(
        id=voucher, company_id=ctx.company_id, order_id=order.row["id"], completion_no=n, good=fmt_qty(plan.good),
        scrapped=fmt_qty(plan.scrapped), value=format(total, "f"),
        posting_id=None if posted is None else posted.posting_id, finished_line_no=got["line_no"],
        lot=lot, serial=serial, lot_id=marks.get("lot_id"), serial_id=marks.get("serial_id"),
        components=json.dumps(components, sort_keys=True), posting_date=plan.date, created_at=now()))
    unit = order.item["unit"]
    sh = Shown(ctx.currency)
    value = sh.amount(total, "value", order.number)
    scrap = say("done_scrap", qty=fmt_qty(plan.scrapped), unit=unit) if plan.scrapped else ""
    data = {"voucher_type": VOUCHER, "voucher_id": voucher, "number": order.number, "completion": n,
            "good": fmt_qty(plan.good), "scrapped": fmt_qty(plan.scrapped), "value": format(total, "f"),
            "posting_date": plan.date.isoformat()}
    data.update({k: v for k, v in (("lot", lot), ("serial", serial)) if v is not None})
    if plan.operations:
        data["share"] = format(plan.share, "f")
        data["operations"] = [{"operation": op.operation, "account": op.account, "share": money(share.cost, ctx.currency)}
                              for op, share in zip(plan.operations, plan.shares)]
    return Result(say("done", good=fmt_qty(plan.good), unit=unit, item=order.item["name"], number=order.number,
                      value=value, currency=ctx.currency, scrap=scrap, day=display_day(plan.date)),
                  data, [value], sh.amounts)


# ---------------------------------------------------------------- close_work_order

class CloseWorkOrder(OrderRef):
    pass


def plan_close(ctx: Ctx, inp: CloseWorkOrder) -> tuple[Order, Progress]:
    order = find_order(ctx, inp.order)
    status, number = order.row["status"], order.number
    if status == "draft":
        raise Refusal(say("not_released", number=number), "mfg_not_released", number=number)
    if status in ("closed", "cancelled"):
        raise Refusal(say(f"already_{status}", number=number), f"already_{status}", number=number)
    return order, progress(ctx, order.row["id"])


def preview_close(ctx: Ctx, inp: CloseWorkOrder) -> Preview:
    order, done = plan_close(ctx, inp)
    unit = order.item["unit"]
    sh = Shown(ctx.currency)
    sh.title(say("close_title"))
    sh.line(say("order"), order.makes())
    sh.line(say("completed"), say("completed_value", good=fmt_qty(done.good), scrapped=fmt_qty(done.scrapped)))
    sh.line(say("left"), say("units", qty=fmt_qty(order.qty - done.good), unit=unit))
    sh.book(say("close_book"))
    card = sh.card()
    rows = order.read_set | {("mfg_work_order_completion", c["id"]) for c in done.completions}
    return Preview(card, _token(card, sorted(rows)))


def read_set_close(ctx: Ctx, inp: CloseWorkOrder) -> list[tuple[str, str]]:
    order, done = plan_close(ctx, inp)
    return sorted(order.read_set | {("mfg_work_order_completion", c["id"]) for c in done.completions})


def commit_close(ctx: Ctx, inp: CloseWorkOrder, key: str) -> Result:
    order, done = plan_close(ctx, inp)
    _set_status(ctx, order, ("released",), "closed")
    return Result(say("closed_done", number=order.number, good=fmt_qty(done.good), ordered=fmt_qty(order.qty),
                      unit=order.item["unit"], item=order.item["name"]),
                  {"number": order.number, "status": "closed", "completed": fmt_qty(done.good),
                   "scrapped": fmt_qty(done.scrapped), "left": fmt_qty(order.qty - done.good)})


# ---------------------------------------------------------------- cancel_work_order

class CancelWorkOrder(Input):
    order: str = Field(min_length=1, max_length=40, description="The work order, by its number (WO-...).")
    date: dt.date | None = Field(default=None, description="The date the completions are reversed on; leave out "
                                                           "for today, or for the day of a completion that is "
                                                           "after today.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A cancel with nothing completed reverses nothing, so it takes no date."""
        row = order_row(ctx, self.order)
        return row is not None and not progress(ctx, row["id"]).completions


@dataclass
class Undo:
    completion: dict
    posting: list[ledger.Line]  # the mirror of the completion's posting


@dataclass
class CancelPlan:
    order: Order
    undo: list[Undo]  # newest first
    date: dt.date
    read_set: list[tuple[str, str]]
    bin_rows: list[dict] | None

    @property
    def value(self) -> Decimal:
        return sum((Decimal(u.completion["value"]) for u in self.undo), ZERO)


def plan_cancel(ctx: Ctx, inp: CancelWorkOrder) -> CancelPlan:
    """Each completion's reversal, newest first, as stock and the ledger would make it, writing nothing. Each is
    checked as the stock and its bins will stand once the newer completions of the order are reversed: stock refuses
    one whose goods have moved since outside the order, or whose bin no longer holds what the reversals take out of
    it together, in its own words."""
    order = find_order(ctx, inp.order)
    if order.row["status"] == "cancelled":
        raise Refusal(say("already_cancelled", number=order.number), "already_cancelled", number=order.number)
    done = progress(ctx, order.row["id"])
    # a completion dated after today is undone on its own day: stock dates no movement after today but that one
    latest = max((c["posting_date"] for c in done.completions), default=ctx.today)
    when = inp.date or max(latest, ctx.today)
    rows = set(order.read_set) | {("mfg_work_order_operation", op.id) for op in frozen(ctx, order.row["id"])}
    completions = list(reversed(done.completions))
    bin_rows = None
    if completions:
        vouchers = [{"voucher_type": VOUCHER, "voucher": c["id"]} for c in completions]
        stock_preview = _stock(ctx, "preview_reverse_consumed", {
            "original": vouchers[-1], "reversal_date": when.isoformat(), "reversed_first": vouchers[:-1],
        })
        rows.update(tuple(r) for r in stock_preview["read_set"])
        bin_rows = stock_preview.get("card_rows")
    undo = []
    for c in completions:
        lines = [] if c["posting_id"] is None else ledger.check_reverse(ctx, c["posting_id"], when)
        rows.add(("mfg_work_order_completion", c["id"]))
        undo.append(Undo(c, lines))
    return CancelPlan(order, undo, when, sorted(rows), bin_rows)


def preview_cancel(ctx: Ctx, inp: CancelWorkOrder) -> Preview:
    plan = plan_cancel(ctx, inp)
    order = plan.order
    sh = Shown(ctx.currency)
    sh.title(say("cancel_title"))
    sh.line(say("order"), order.makes())
    if not plan.undo:
        sh.book(say("cancel_nothing"))
    else:
        sh.line(say("reversal_date"), display_day(plan.date))
        for u in plan.undo:
            c = u.completion
            sh.line(say("completion", n=c["completion_no"]), say(
                "completion_value", qty=c["good"], unit=order.item["unit"], item=order.item["name"],
                value=sh.amount(Decimal(c["value"])), currency=ctx.currency, day=display_day(c["posting_date"])))
        _rows(sh, plan.bin_rows)
        sh.line(say("reversed"), say("reversed_value", value=sh.amount(plan.value), currency=ctx.currency))
        posting = [ln for u in plan.undo for ln in u.posting]
        if posting:
            _book(ctx, sh, posting)
        else:
            sh.book(say("no_posting_book"))
        if inp.date is None and plan.date > ctx.today:
            iso = plan.date.isoformat()
            sh.filled("date", iso, "original_day", say("completion_day", iso=iso, number=order.number))
        else:
            _date_filled(sh, inp, plan.date)
    card = sh.card()
    return Preview(card, _token(card, plan.read_set), needs=ApprovalNeeds(amount=quantize(plan.value, ctx.currency)))


def read_set_cancel(ctx: Ctx, inp: CancelWorkOrder) -> list[tuple[str, str]]:
    return plan_cancel(ctx, inp).read_set


def commit_cancel(ctx: Ctx, inp: CancelWorkOrder, key: str) -> Result:
    plan = plan_cancel(ctx, inp)
    order = plan.order
    for u in plan.undo:  # newest first: each completion's stock entries, then its posting, in this one commit
        c = u.completion
        _stock(ctx, "reverse_consumed", {"original": {"voucher_type": VOUCHER, "voucher": c["id"]},
                                         "reversal_date": plan.date.isoformat(),
                                         "reversal": {"voucher_type": REVERSAL, "voucher": c["id"]}})
        if c["posting_id"] is not None:
            ledger.reverse(ctx, c["posting_id"], plan.date)
    give_back(ctx, order.row["id"])  # reset the absorbed cost and logged units after reversing the postings
    _set_status(ctx, order, ("draft", "released", "closed"), "cancelled")
    data = {"number": order.number, "status": "cancelled", "reversed": len(plan.undo),
            "value": format(plan.value, "f")}
    if not plan.undo:
        return Result(say("cancelled_none", number=order.number), data)
    sh = Shown(ctx.currency)
    value = sh.amount(plan.value, "value", order.number)
    count = len(plan.undo)
    return Result(say("cancelled_done", number=order.number, count=count,
                      word="completion" if count == 1 else "completions", value=value, currency=ctx.currency,
                      day=display_day(plan.date)), {**data, "posting_date": plan.date.isoformat()}, [value], sh.amounts)


# ---------------------------------------------------------------- the contracts

CREATE_CONTRACT = WriteContract(
    CREATE, "manufacturing", "write",
    "Make a work order for finished goods, from a bill of materials revision or from components given by hand.",
    CreateWorkOrder, preview=preview_create, commit=commit_create,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CREATE), read_set=read_set_create,
    moves_money=False, policy_class="ask")
RELEASE_CONTRACT = WriteContract(
    RELEASE, "manufacturing", "write",
    "Release a work order, so it can be completed: what each finished unit consumes is then final.",
    ReleaseWorkOrder, preview=preview_release, commit=commit_release,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=RELEASE), read_set=read_set_release,
    moves_money=False, no_date_reason={"en": NO_DATE["release"]}, policy_class="ask")
COMPLETE_CONTRACT = WriteContract(
    COMPLETE, "manufacturing", "write",
    "Complete good finished units of a released work order, with any scrapped, consuming their components at "
    "book cost.",
    CompleteWorkOrder, preview=preview_complete, commit=commit_complete,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=COMPLETE), read_set=read_set_complete,
    amounts=("value",), moves_money=True, policy_class="routine")
CLOSE_CONTRACT = WriteContract(
    CLOSE, "manufacturing", "write",
    "Close a released work order, even short of its quantity; nothing more is completed or posted.",
    CloseWorkOrder, preview=preview_close, commit=commit_close,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CLOSE), read_set=read_set_close,
    moves_money=False, no_date_reason={"en": NO_DATE["close"]}, policy_class="ask")
CANCEL_CONTRACT = WriteContract(
    CANCEL, "manufacturing", "write",
    "Cancel a work order: every completion is reversed, newest first, stock and ledger together.",
    CancelWorkOrder, preview=preview_cancel, commit=commit_cancel,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CANCEL), read_set=read_set_cancel,
    amounts=("value",), moves_money=True, no_date_reason={"en": NO_DATE["cancel"]}, policy_class="ask")

CONTRACTS = [CREATE_CONTRACT, RELEASE_CONTRACT, COMPLETE_CONTRACT, CLOSE_CONTRACT, CANCEL_CONTRACT]
