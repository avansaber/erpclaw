"""Reverse a landed cost: take its on-hand share back out of stock and give it back to freight.

The reversal takes back exactly the share each line put into stock when the landed cost was added, never a
share worked out again from today's quantities, and gives it back to the bill's expense account the landed
cost stored. It does so only while every unit the landed cost valued is still on hand and still carries the
share: a receipt line holding fewer units than it held then is refused, and so is stock whose cost pool an
issue drew on after the landed cost (under moving average any issue of the item in the warehouse; under FIFO
an issue that took from the receipt's own layer group). The landed cost and its lines stay as they are; a
reversal row marks it reversed, the stock gets one mirror for each value entry, and its posting is reversed.
A reversed landed cost frees its receipt lines for a corrected one, and frees its bill.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import integration, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.outcomes import committed_result

from . import service as s
from . import tables as t
from .traces import document_numbers

NAME = "reverse_landed_cost"
VOUCHER = "stock_landed_cost"
REVERSAL = VOUCHER + ":reversal"
NOTHING_POSTS = "Nothing posts: the landed cost put nothing into stock."
ZERO = Decimal(0)


class ReverseLandedCost(Input):
    landed_cost: str = Field(min_length=1, max_length=30, description=(
        "The landed cost's number, e.g. LC-2026-00001."))
    date: dt.date | None = Field(default=None, description="The reversal date; left out, today.")


@dataclass
class LineBack:
    """One line of the landed cost: its receipt entry, what it stored, and what is on hand now."""

    receipt: str
    ordinal: int
    item: dict
    warehouse: dict
    entry: dict
    stored_qty: Decimal
    on_hand_share: Decimal
    now_qty: Decimal = ZERO


@dataclass
class ReversalPlan:
    landed: dict
    when: dt.date
    lines: list[LineBack]
    total: Decimal
    posting_id: str | None
    mirror: list
    accounts: dict[str, dict]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str] = field(default_factory=dict)


def _live_choices(ctx: Ctx) -> list[str]:
    """The newest landed-cost numbers not reversed, for the question when a number fits nothing."""
    lc, rev = t.landed_cost, t.landed_cost_reversal
    reversed_ = select(rev.c.id).where(rev.c.landed_cost_id == lc.c.id).exists()
    return list(ctx.conn.execute(select(lc.c.number).where(lc.c.company_id == ctx.company_id, ~reversed_).order_by(
        lc.c.created_at.desc(), lc.c.number.desc()).limit(10)).scalars())


def _find(ctx: Ctx, said: str) -> dict:
    """The landed cost the number names, in its issued form, by plain equality."""
    number = said.strip().upper()
    row = ctx.conn.execute(select(t.landed_cost).where(
        t.landed_cost.c.company_id == ctx.company_id, t.landed_cost.c.number == number)).mappings().first()
    if row is not None:
        return dict(row)
    labels = _live_choices(ctx)
    if not labels:
        raise Refusal(f"I can't find landed cost '{said.strip()}': the books hold no landed cost to reverse.",
                      "landed_cost_unknown", landed_cost=said.strip())
    raise Refusal(f"I can't find landed cost '{said.strip()}'. The newest landed costs are: {'; '.join(labels)}. "
                  "Which one?", "landed_cost_unknown", options=labels, field="landed_cost",
                  choices=[{"label": name, "ref": name} for name in labels])


def _value_entries(ctx: Ctx, landed_id: str) -> list[dict]:
    """The landed cost's value entries, in line order."""
    e = t.entry
    return [dict(r) for r in ctx.conn.execute(select(e).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == VOUCHER, e.c.voucher_id == landed_id,
        e.c.direction == "adj", e.c.reverses_entry_id.is_(None)).order_by(e.c.line_no)).mappings()]


def _check_pool(ctx: Ctx, landed: dict, value: dict, method: str, item: dict, warehouse: dict) -> None:
    """Refuse when an issue after the value entry drew on the stock it valued: under moving average any issue
    of the pair, under FIFO a take from the receipt's own layer group."""
    e = t.entry
    if method == "fifo":
        group = ctx.conn.execute(select(t.layer.c.group_id).where(
            t.layer.c.entry_id == value["against_entry_id"])).scalar_one()
        moved = ctx.conn.execute(select(t.take.c.id).join(e, e.c.id == t.take.c.entry_id).where(
            t.take.c.company_id == ctx.company_id, t.take.c.group_id == group, t.take.c.kind == "take",
            e.c.seq > value["seq"])).first()
    else:
        moved = ctx.conn.execute(select(e.c.id).where(
            e.c.company_id == ctx.company_id, e.c.item_id == value["item_id"],
            e.c.warehouse_id == value["warehouse_id"], e.c.direction == "out", e.c.seq > value["seq"])).first()
    if moved is not None:
        number = landed["number"]
        raise Refusal(f"{item['name']} in {warehouse['name']} was issued after {number} from the stock it valued, "
                      f"so part of its share is in cost of goods sold. {number} cannot be reversed.",
                      "landed_cost_stock_moved", landed_cost=number, item=item["name"],
                      warehouse=warehouse["name"])


def plan_reversal(ctx: Ctx, inp: ReverseLandedCost) -> ReversalPlan:
    """Check the whole reversal without writing."""
    landed = _find(ctx, inp.landed_cost)
    number = landed["number"]
    if ctx.conn.execute(select(t.landed_cost_reversal.c.id).where(
            t.landed_cost_reversal.c.landed_cost_id == landed["id"])).first() is not None:
        raise Refusal(f"{number} has already been reversed.", "already_reversed", landed_cost=number)
    when = inp.date or ctx.today
    posting = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.voucher_id == landed["id"], m.posting.c.reverses_posting_id.is_(None))).scalar()
    mirror: list = []
    if posting is not None:
        mirror = ledger.check_reverse(ctx, posting, when)
    else:
        if when < landed["posting_date"]:
            raise Refusal("A reversal cannot be dated before the entry it reverses.", "reversal_before_original")
        ledger.open_period(ctx, when)
    period = dict(ledger.open_period(ctx, when))
    rows = [dict(r) for r in ctx.conn.execute(select(t.landed_cost_line).where(
        t.landed_cost_line.c.company_id == ctx.company_id,
        t.landed_cost_line.c.landed_cost_id == landed["id"]).order_by(t.landed_cost_line.c.line_no)).mappings()]
    entries = {r["id"]: dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id,
        t.entry.c.id.in_([r["receipt_entry_id"] for r in rows]))).mappings()}
    numbers = document_numbers(ctx, [(x["voucher_type"], x["voucher_id"]) for x in entries.values()])
    held = s.receipts_on_hand(ctx, list(entries))
    lines = []
    for row in rows:
        entry = entries[row["receipt_entry_id"]]
        lines.append(LineBack(numbers[(entry["voucher_type"], entry["voucher_id"])], entry["line_no"],
                              s.company_item(ctx, entry["item_id"]), s.warehouse(ctx, entry["warehouse_id"]),
                              entry, row["on_hand_qty"], row["on_hand_share"], held[entry["id"]]))
    for line in lines:
        if line.on_hand_share > 0 and line.now_qty < line.stored_qty:
            raise Refusal(f"{line.receipt} line {line.ordinal} holds {fmt_qty(line.now_qty)} on hand, fewer than the "
                          f"{fmt_qty(line.stored_qty)} {number} valued: the part sold since carried its share into "
                          f"cost of goods sold. {number} cannot be reversed.", "landed_cost_units_gone",
                          landed_cost=number, receipt=line.receipt, line=line.ordinal,
                          on_hand=fmt_qty(line.now_qty), valued=fmt_qty(line.stored_qty))
    values = _value_entries(ctx, landed["id"])
    methods = {}
    read: set[tuple[str, str]] = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]),
                                  ("fiscal_period", period["id"]), ("stock_landed_cost", landed["id"])}
    read |= {("stock_landed_cost_line", r["id"]) for r in rows}
    read |= {("stock_ledger_entry", key) for key in entries}
    for value in values:
        item, wh = s.company_item(ctx, value["item_id"]), s.warehouse(ctx, value["warehouse_id"])
        stock_row = s.stock_item(ctx, value["item_id"])
        methods[value["item_id"]] = stock_row["method"]
        _check_pool(ctx, landed, value, stock_row["method"], item, wh)
        heads = s.stock_heads(ctx, value["item_id"], value["warehouse_id"])
        s.check_date(ctx, when, heads[0] if heads else None)
        if heads:
            read.add(("stock_head", heads[0]["id"]))
        read.add(("stock_ledger_entry", value["id"]))
        if stock_row["method"] == "fifo":
            group = ctx.conn.execute(select(t.layer.c.group_id).where(
                t.layer.c.entry_id == value["against_entry_id"])).scalar_one()
            read |= {("stock_layer_take", key) for key in ctx.conn.execute(select(t.take.c.id).where(
                t.take.c.company_id == ctx.company_id, t.take.c.group_id == group)).scalars()}
    total = sum((line.on_hand_share for line in lines), ZERO)
    accounts: dict[str, dict] = {}
    if posting is not None:
        read.add(("posting", posting))
        read |= {("ledger_entry", key) for key in ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.posting_id == posting)).scalars()}
        for line in mirror:
            accounts[line.account_id] = dict(ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.id == line.account_id)).mappings().one())
    read |= {("account", key) for key in accounts}
    mode, external = integration.system_of_record(ctx, "accounting")
    codes: dict[str, str] = {}
    if mode == "external" and mirror:
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        read.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    return ReversalPlan(landed, when, lines, total, posting, mirror, accounts, sorted(read), mode, external, codes)


def preview_reversal(ctx: Ctx, inp: ReverseLandedCost) -> Preview:
    plan = plan_reversal(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(f"Reverse landed cost {plan.landed['number']}")
    original = plan.landed["posting_date"]
    sh.line("Original date", f"{original.day} {original:%b %Y}")
    sh.line("Reversal date", f"{plan.when.day} {plan.when:%b %Y}")
    sh.line("Bill", plan.landed["bill_number"])
    for line in plan.lines:
        stored, held = sh.quantity(fmt_qty(line.stored_qty)), sh.quantity(fmt_qty(line.now_qty))
        back = sh.amount(line.on_hand_share)
        sh.line(f"{line.item['name']} ({line.receipt} line {line.ordinal})",
                f"{stored} on hand when added, {held} on hand now; {back} back to freight")
    sh.line("Back to freight", f"{sh.amount(plan.total)} {ctx.currency}")
    if not plan.mirror:
        sh.book(NOTHING_POSTS)
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for posting_line in plan.mirror:
            account = plan.accounts[posting_line.account_id]
            side, value = (("debit", posting_line.debit) if posting_line.debit
                           else ("credit", posting_line.credit))
            mapped = f" (external account {plan.codes[posting_line.account_id]})" \
                if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def reversal_read_set(ctx: Ctx, inp: ReverseLandedCost) -> list[tuple[str, str]]:
    return plan_reversal(ctx, inp).read_set


def commit_reversal(ctx: Ctx, inp: ReverseLandedCost, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_reversal(ctx, inp)
    landed = plan.landed
    ctx.conn.execute(t.landed_cost_reversal.insert().values(
        id=new_id(), company_id=ctx.company_id, landed_cost_id=landed["id"], posting_date=plan.when,
        operation_key=key, created_by=ctx.actor, created_at=now()))
    if _value_entries(ctx, landed["id"]):
        s.take_back_value(ctx, VOUCHER, landed["id"], plan.when)
    if plan.posting_id is not None:
        ledger.reverse(ctx, plan.posting_id, plan.when)
    sh = Shown(ctx.currency)
    number = landed["number"]
    back = sh.amount(plan.total, "back_to_freight", number)
    if plan.mirror:
        text = f"Reversed {number}: {back} {ctx.currency} goes back from stock to freight."
    else:
        text = f"Reversed {number}. {NOTHING_POSTS}"
    return Result(text, {"voucher_type": REVERSAL, "voucher_id": landed["id"], "number": number,
                         "posting_date": plan.when.isoformat()}, [back], sh.amounts)


REVERSE_LANDED_COST = WriteContract(
    NAME, "stock", "write",
    "Reverse a landed cost: its on-hand share goes back from stock to the freight expense account, while "
    "the goods it valued are still on hand. Its receipt lines and its bill are then free again.",
    ReverseLandedCost, preview=preview_reversal, commit=commit_reversal,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=reversal_read_set, planned=None, amounts=("back_to_freight",), moves_money=True, policy_class="ask")

CONTRACTS = [REVERSE_LANDED_COST]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="stock", place=1220)},
    "rights": {NAME: "reverse"},
    "approval_amounts": [NAME],
}
