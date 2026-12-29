"""Goods sold and delivered but not yet invoiced, taken back into stock.

A customer sends back part of a delivery, or all of it, before it is
invoiced. The return goes back against the delivery lines it left by, at
the cost they left at, through the one stock-return plan; the posting
takes the cost back (inventory debit, cost of goods sold credit). Only
what is still uninvoiced comes back: an invoiced delivery goes by a
credit note, as before. The order's delivered quantities step back, so
a fully returned order reads as submitted again and can be cancelled.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, model_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import customer_label, find_item
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.previews import show_card_rows

from . import attachments as at
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw
from .invoices import Number, _money, _period, _stock_books


class ReturnItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description=uw.QUANTITY_BACK_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD_COUNT)
    lot: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The lot the goods come back into, only when the owner named one.")
    serial: str | None = Field(
        default=None, max_length=140, exclude_if=ss.not_named,
        description="The serial number that comes back, only when the owner named one.")


class RecordSalesReturn(Input):
    delivery: str = Field(
        description="The delivery it comes back against, e.g. DN-2026-00001.", max_length=30)
    items: list[ReturnItem] | None = Field(
        default=None, max_length=20, description="What comes back, unless the owner returns everything.")
    everything: bool = Field(
        default=False, description="true only if the owner returns the whole delivery.")
    date: dt.date | None = Field(
        default=None, description="The return's date, only if the owner said one (ISO).")

    @model_validator(mode="after")
    def _items_or_everything(self):
        if bool(self.items) == self.everything:
            raise ValueError("a return names what comes back, or returns everything, not both")
        return self


@dataclass
class ReturnLine:
    """One delivery line's quantity coming back: the delivery line, its item, and the stock part against the
    issue it left by, which carries the quantity, the lot and serial named and, once planned, its cost."""
    delivery_line: dict
    item: dict
    part: ss.Part
    asked: int | None = None  # the line of the input it comes back for (none when everything comes back)


@dataclass
class Asked:
    """One asked line as the unit warning reads it: its item, what the delivery brought of it, and what of it could
    still come back before this line."""
    item: dict
    delivered: Decimal
    left: Decimal


@dataclass
class ReturnPlan:
    delivery: dict
    order: dict
    customer: dict
    when: dt.date
    lines: list[ReturnLine]
    total: Decimal
    stock_lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    asks: list[Asked]  # one for each line asked; none when everything comes back


def _asked(ctx: Ctx, delivery: dict, mine: list[dict], items: dict[str, dict], left_of: dict[str, Decimal],
           li: ReturnItem) -> tuple[list[tuple[dict, Decimal]], Asked]:
    """One asked item against the delivery's lines of that item, oldest first, each taking at most what is still
    uninvoiced there; `left_of` is drawn down as it goes, so a second ask of the same item takes what is left. Beside
    what it takes, what the delivery brought of the item and what could come back before it."""
    item = find_item(ctx, li.item)
    on = [d for d in mine if items[d["order_line_id"]]["id"] == item["id"]]
    if not on:
        raise Refusal(f"{delivery['number']} has no {item['name']} on it.", "item_not_on_delivery")
    on = [d for d in on if d["stock_entry_id"] is not None]
    if not on:
        raise Refusal(f"{item['name']} on {delivery['number']} was not delivered from stock, so nothing of it "
                      "comes back into stock.", "delivery_not_stock")
    need = to_decimal(li.quantity)
    left = sum((left_of[d["id"]] for d in on), ss.ZERO)
    delivered = sum((to_decimal(d["quantity"]) for d in on), ss.ZERO)
    if need > left:
        raise Refusal(f"Only {fmt_qty(left)} of the {fmt_qty(delivered)} {item['name']} on {delivery['number']} "
                      f"can come back, not {fmt_qty(need)}: the rest is invoiced or already returned, and invoiced "
                      "goods come back by a credit note.", "return_exceeds_uninvoiced", left=fmt_qty(left))
    if (li.lot or "").strip():  # a named lot goes first to a delivery that holds it
        on = sorted(on, key=lambda d: not ss.holds_lot(
            ctx, ss.Part("sales_delivery", delivery["id"], d["stock_line"], d["warehouse_id"], "", delivery["number"],
                         ss.ZERO), li.lot))
    taken = []
    for d in on:
        take = min(need, left_of[d["id"]])
        if take <= 0:
            continue
        left_of[d["id"]] -= take
        need -= take
        taken.append((d, take))
        if need == 0:
            break
    return taken, Asked(item, delivered, left)


def _plan_return(ctx: Ctx, inp: RecordSalesReturn) -> ReturnPlan:
    """What a return takes back: each line against one stock delivery line of the delivery, at most what is
    still uninvoiced there by the one delivered rule; everything takes every stock line's uninvoiced rest. Each
    asked line carries the lot and serial it named, or none. Its cost is the stock-return plan's."""
    delivery = at.find_delivery(ctx, inp.delivery)
    order = dict(ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == delivery["order_id"])).mappings().one())
    ss.refuse_if_cancelled(order)
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A return can't be dated in the future.", "future_date")
    if when < delivery["posting_date"]:
        raise Refusal(f"A return dated {when:%d %b %Y} can't take back {delivery['number']}, delivered "
                      f"{delivery['posting_date']:%d %b %Y}.", "return_before_delivery")
    state = ss.order_state(ctx, order)
    by_id = ss.items_by_id(ctx, {ln["item_id"] for ln in state.lines})
    items = {ln["id"]: by_id[ln["item_id"]] for ln in state.lines}  # per order line
    line_no = {ln["id"]: ln["line_no"] for ln in state.lines}  # the delivery's lines in the order's line order
    mine = sorted((d for d in state.deliveries if d["delivery_id"] == delivery["id"]),
                  key=lambda d: (line_no[d["order_line_id"]], d["stock_line"] or 0))
    left_of = {d["id"]: state.uninvoiced(d) for d in mine if d["stock_entry_id"] is not None}
    whole = dict(left_of)  # what each delivery line may still take back, before this return takes any
    picked: list[tuple[dict, Decimal, str | None, str | None, int | None]] = []
    asks: list[Asked] = []
    if inp.everything:
        picked = [(d, left_of[d["id"]], None, None, None) for d in mine if left_of.get(d["id"], ss.ZERO) > 0]
        if not picked:
            raise Refusal(f"Nothing on {delivery['number']} can come back into stock: what it delivered from stock "
                          "is invoiced or already returned, or it delivered nothing from stock.", "nothing_to_return")
    else:
        for k, li in enumerate(inp.items or []):
            taken, ask = _asked(ctx, delivery, mine, items, left_of, li)
            picked += [(d, qty, li.lot or None, li.serial or None, k) for d, qty in taken]
            asks.append(ask)
    ss.guard(ctx, [items[d["order_line_id"]] for d, _, _, _, _ in picked])
    lines: list[ReturnLine] = []
    used: dict = {}
    for d, qty, lot, serial, k in picked:  # one part for each lot or serial it comes back to
        item = items[d["order_line_id"]]
        issue = ss.Part("sales_delivery", delivery["id"], d["stock_line"], d["warehouse_id"], "", delivery["number"],
                        whole[d["id"]])
        parts, need = ss.take_parts(ctx, [issue], qty, item["name"], delivery["number"], lot, serial, used)
        if need > 0:
            raise Refusal(f"Only {fmt_qty(qty - need)} of {item['name']} on {delivery['number']} can still come "
                          "back into stock.", "return_exceeds_issue")
        lines += [ReturnLine(d, item, part, k) for part in parts]
    stock_lines, read_set = ss.plan_stock_return(ctx, when, [line.part for line in lines],
                                                 voucher_type="sales_return")
    for line in lines:
        names = {w["warehouse"]: w["name"] for w in ss.holdings(ctx, line.item)}
        line.part.warehouse_name = names.get(line.part.warehouse, "")
    total = sum((line.part.cost for line in lines), ss.ZERO)
    customer = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == order["customer_id"])).mappings().one())
    if stock_lines:  # no card for a posting the books would refuse
        ledger.check_post(ctx, when, "sales_return", None, stock_lines)
    return ReturnPlan(delivery, order, customer, when, lines, total, stock_lines, read_set, asks)


def _in_stock_units(ctx: Ctx, inp: RecordSalesReturn) -> tuple[RecordSalesReturn, list]:
    """The return as every later step reads it: each line said in a unit put into the item's stock unit, once, here;
    and beside it what each line said, for the card only."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    lines, said = uw.in_stock_units(ctx, inp.items, ctx.currency, priced=False)
    return inp.model_copy(update={"items": lines}), said


def preview_return(ctx: Ctx, inp: RecordSalesReturn) -> Preview:
    inp, said = _in_stock_units(ctx, inp)
    plan = _plan_return(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Delivery", f"{plan.delivery['number']} for {plan.order['number']}")
    sh.line("Customer", customer_label(ctx, plan.customer))
    parts_of = [line.asked for line in plan.lines]
    book_units = uw.books_units(ctx, [], said)
    for line in plan.lines:  # where each quantity goes back, and at what cost: inside the digest
        p = line.part
        row = f"{fmt_qty(p.qty)} x {line.item['name']} into {p.warehouse_name} at {sh.amount(p.cost)}"
        if line.asked is not None and said[line.asked] is not None and parts_of.count(line.asked) == 1:
            row = uw.with_unit_words(ctx, sh, row, line.item, p.qty, book_units, said[line.asked])
        sh.line("Return", row)
        show_card_rows(sh, p.card_rows)
    sh.line("Total cost", _money(sh, plan.total))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    # a line with no unit whose count looks like cases of what the delivery brought in whole cases: a warning, and
    # the card asks; everything names no count
    doubts = ud.find(ctx, plan.customer["id"],
                     [ud.Line(a.item, to_decimal(li.quantity), None, said[k], a.delivered, a.left)
                      for k, (li, a) in enumerate(zip(inp.items or [], plan.asks))], ctx.currency)
    ud.show(sh, doubts)
    _stock_books(sh, ctx, plan.stock_lines)
    if not plan.stock_lines:
        sh.book("Nothing posts to the books: the returned goods cost nothing.")
    sh.title("Record a sales return")
    return Preview(sh.card(), state_token(plan.delivery["id"], plan.order["status"], plan.when, plan.total,
                                     *[(line.delivery_line["id"], line.part.stock_line, line.part.qty,
                                        line.part.lot, line.part.serial, line.part.cost) for line in plan.lines]),
                  needs=ApprovalNeeds(amount=plan.total), policy_class=ss.card_class(doubts.ask))


def read_set_return(ctx: Ctx, inp: RecordSalesReturn) -> list[tuple[str, str]]:
    inp, _ = _in_stock_units(ctx, inp)
    plan = _plan_return(ctx, inp)
    return [("company", ctx.company_id), _period(ctx, plan.when), ("sales_order", plan.order["id"]),
            ("sales_delivery", plan.delivery["id"]),
            *[("sales_delivery_line", line.delivery_line["id"]) for line in plan.lines],
            *plan.read_set]


def _return_result(ctx: Ctx, number: str, delivery: str, order: str, status: str, total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", number)
    words = status.replace("_", " ")
    return Result(f"Recorded sales return {number} against {delivery} on {order}: goods at a cost of {shown}; "
                  f"the order is now {words}.",
                  {"number": number, "total": str(total)}, [shown], sh.amounts)


def commit_return(ctx: Ctx, inp: RecordSalesReturn, key: str) -> Result:
    inp, _ = _in_stock_units(ctx, inp)
    plan = _plan_return(ctx, inp)
    number = next_number(ctx, "SR", plan.when)
    ledger.lock_chain(ctx)
    order = ss.lock_order(ctx, plan.order["id"])
    ss.refuse_if_cancelled(order)
    rid = new_id()
    ctx.conn.execute(t.return_.insert().values(
        id=rid, company_id=ctx.company_id, number=number, delivery_id=plan.delivery["id"],
        posting_date=plan.when, currency=ctx.currency, total_cost=plan.total, operation_key=key,
        created_by=ctx.actor, created_at=now()))
    stock_lines: list[ledger.Line] = []
    cost = ss.ZERO
    for n, line in enumerate(plan.lines, 1):
        p = line.part
        out = ss.return_part(ctx, "sales_return", rid, plan.when, p)
        stock_lines += ss.lines_of(out["ledger_lines"])
        cost += to_decimal(out["cost"])
        ctx.conn.execute(t.return_line.insert().values(
            id=new_id(), company_id=ctx.company_id, return_id=rid, line_no=n,
            delivery_line_id=line.delivery_line["id"], qty=p.qty, cost=to_decimal(out["cost"]),
            entry_id=out["entry_id"]))
    if cost != plan.total:  # the header carries the planned total; the stock moved since the card was read
        raise Refusal("The stock changed while the return was being saved; nothing was saved.", "conflict")
    lines = ss.summed(stock_lines)
    if lines:
        ledger.post(ctx, plan.when, "sales_return", rid, lines)
    status = ss.set_order_status(ctx, order)
    audit(ctx, "record_sales_return", "sales_return", rid,
          detail={"number": number, "delivery": plan.delivery["number"], "total": str(plan.total)})
    return _return_result(ctx, number, plan.delivery["number"], plan.order["number"], status, plan.total)


def return_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed return by its operation key, from its stored outcome."""
    return committed_result(ctx, key, contract="record_sales_return")


RECORD_SALES_RETURN = WriteContract(
    "record_sales_return", "sales", "write",
    "Take delivered but uninvoiced goods back into stock against a delivery.",
    RecordSalesReturn, preview=preview_return, commit=commit_return,
    find_by_operation_key=return_by_key, read_set=read_set_return, amounts=("total",),
    moves_money=True, policy_class="routine")

CONTRACTS = [RECORD_SALES_RETURN]

DECLARES = {"tool_areas": {"record_sales_return": ToolPlace(area="quotes_orders", place=1000)},
            "approval_amounts": ["record_sales_return"]}
