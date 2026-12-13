"""Count plans: freeze one warehouse's books figures for its count.

A plan lists every item the warehouse holds above zero, with the
quantity and value the books show now, and stores them with the
pair's head sequence, so the later count entry can see pairs that
moved since. A plan posts nothing. One warehouse holds at most one
plan that no count has entered.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import metadata
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.money import fmt_qty, quantize
from erpclaw_core.numbering import next_number

from . import service as s, tables as t

NAME = "plan_stock_count"
SERIES = "CP"
AREA = "stock_counts"
PLACE = 20
COUNT_OPEN = "count_open"
PLAN_DATE_PAST = "plan_date_past"
COUNT_PLAN_UNKNOWN = "count_plan_unknown"
FOLD_AFTER = 60
FOLD_SHOW = 50
ZERO = Decimal(0)

#: The counts area, which this module opens for the count tools that join it later.
DECLARES = {
    "areas": [AreaDecl(key=AREA, words="stock counts: count plans, count sheets, stock value against the ledger",
                       place=72)],
    "series": [SERIES],
    "tool_areas": {NAME: ToolPlace(area=AREA, place=PLACE)},
}


class PlanStockCount(Input):
    warehouse: str = Field(min_length=1, max_length=140, description="The warehouse to count, by name.")
    date: dt.date | None = Field(default=None, description="The count's day, today or later; today when not sent.")


@dataclass
class PlanLine:
    """One frozen line: an item, one of its lots, or its stock held outside any lot."""

    number: int
    item: dict
    lot: dict | None
    qty: Decimal
    value: Decimal
    head_seq: int
    label: str


@dataclass
class PlanDraft:
    warehouse: dict
    date: dt.date
    filled: list[dict]
    lines: list[PlanLine]
    total: Decimal
    read_set: list[tuple[str, str]]


@dataclass
class LotOnHand:
    lot: dict
    qty: Decimal
    value: Decimal


@dataclass
class FoundPlan:
    """A plan by its number, for the count entry: the plan, its warehouse, its
    lines (each with its item and lot rows), and the entered count's number."""

    plan: dict
    warehouse: dict
    lines: list[dict]
    entered_number: str | None


def _plan_tables():
    """The plan tables by their SQL names; the stock tables own them."""
    found = metadata.tables
    return found["stock_count_plan"], found["stock_count_line"]


def _lots_on_hand(ctx: Ctx, item_id: str, warehouse_id: str) -> list[LotOnHand]:
    """Each lot the pair holds above zero, with its entries' value, by expiry:
    dated lots first, then lots with no expiry, then by making, then by number."""
    lots = metadata.tables["stock_lot"]
    entry = t.entry
    rows = ctx.conn.execute(select(entry.c.lot_id, entry.c.direction, entry.c.qty, entry.c.value).where(
        entry.c.company_id == ctx.company_id, entry.c.item_id == item_id,
        entry.c.warehouse_id == warehouse_id, entry.c.lot_id.is_not(None))).all()
    held: dict[str, list[Decimal]] = {}
    for lot_id, direction, qty, value in rows:
        pair = held.setdefault(lot_id, [ZERO, ZERO])
        sign = 1 if direction == "in" else -1
        pair[0] += sign * qty
        pair[1] += sign * value
    out = []
    for lot_id, (qty, value) in held.items():
        if qty <= 0:
            continue
        lot = ctx.conn.execute(select(lots).where(
            lots.c.company_id == ctx.company_id, lots.c.id == lot_id)).mappings().one()
        out.append(LotOnHand(dict(lot), qty, value))
    out.sort(key=lambda row: (row.lot["expiry_date"] is None, row.lot["expiry_date"] or dt.date.max,
                              row.lot["created_at"], row.lot["number"]))
    return out


def _refuse_open_plan(ctx: Ctx, warehouse: dict) -> None:
    """One open plan for each warehouse: a plan no count has entered refuses another."""
    plans, _ = _plan_tables()
    voucher = t.voucher
    rows = ctx.conn.execute(select(plans).where(
        plans.c.company_id == ctx.company_id, plans.c.warehouse_id == warehouse["id"]).order_by(
        plans.c.number)).mappings().all()
    for row in rows:
        entered = ctx.conn.execute(select(voucher.c.number).where(
            voucher.c.company_id == ctx.company_id, voucher.c.count_plan_id == row["id"])).scalar_one_or_none()
        if entered is None:
            raise Refusal(f"{warehouse['name']} already has an open count plan, {row['number']}; "
                          f"enter its count first.", COUNT_OPEN)


def _line_label(item: dict, lot: dict | None) -> str:
    return item["name"] if lot is None else f"{item['name']} lot {lot['number']}"


def plan_count_plan(ctx: Ctx, inp: PlanStockCount, *, lock: bool = False) -> PlanDraft:
    warehouse = masters._match(s.warehouses(ctx), inp.warehouse, "warehouse")
    when = inp.date or ctx.today
    if when < ctx.today:
        raise Refusal(f"The count's day {when.isoformat()} is past; plan for today or later.", PLAN_DATE_PAST,
                      field="date")
    filled = [] if inp.date is not None else [
        {"field": "date", "value": when.isoformat(), "why": "today",
         "text": f"{when.isoformat()}: you did not send date, so today is used."}]
    _refuse_open_plan(ctx, warehouse)
    query = select(t.head).where(t.head.c.company_id == ctx.company_id,
                                 t.head.c.warehouse_id == warehouse["id"])
    if lock:
        query = ledger.for_update(ctx, query)
    heads = [dict(row) for row in ctx.conn.execute(query).mappings()]
    rows: set[tuple[str, str]] = {("company", ctx.company_id), ("stock_warehouse", warehouse["id"])}
    rows.update(("stock_head", head["id"]) for head in heads)
    items = {row["id"]: dict(row) for row in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_([head["item_id"] for head in heads] or [None]))).mappings()} if heads else {}
    stock_rows = {row["item_id"]: row["id"] for row in ctx.conn.execute(select(t.stock_item).where(
        t.stock_item.c.company_id == ctx.company_id,
        t.stock_item.c.item_id.in_([head["item_id"] for head in heads] or [None]))).mappings()} if heads else {}
    lines: list[PlanLine] = []
    total = ZERO
    held = sorted((head for head in heads if head["qty"] > 0), key=lambda head: items[head["item_id"]]["name"])
    for head in held:
        item = items[head["item_id"]]
        rows.add(("item", item["id"]))
        if head["item_id"] in stock_rows:
            rows.add(("stock_item", stock_rows[head["item_id"]]))
        if item.get("lot_tracked"):
            lots = _lots_on_hand(ctx, item["id"], warehouse["id"])
            for found in lots:
                lines.append(PlanLine(len(lines) + 1, item, found.lot, found.qty, found.value,
                                      head["last_seq"], _line_label(item, found.lot)))
            rest_qty = head["qty"] - sum((found.qty for found in lots), ZERO)
            rest_value = head["value"] - sum((found.value for found in lots), ZERO)
            if rest_qty > 0:
                lines.append(PlanLine(len(lines) + 1, item, None, rest_qty, rest_value, head["last_seq"],
                                      _line_label(item, None)))
        else:  # goods without lots, and goods tracked by serial: one line for the item
            lines.append(PlanLine(len(lines) + 1, item, None, head["qty"], head["value"], head["last_seq"],
                                  _line_label(item, None)))
    total = sum((line.value for line in lines), ZERO)
    return PlanDraft(warehouse, when, filled, lines, total, sorted(rows))


def find_count_plan(ctx: Ctx, number: str) -> FoundPlan:
    """A plan by its number, with its lines and the entered count's number, if any."""
    plans, stored = _plan_tables()
    plan = ctx.conn.execute(select(plans).where(
        plans.c.company_id == ctx.company_id, plans.c.number == number)).mappings().first()
    if plan is None:
        raise Refusal(f"{ctx.company_name} has no count plan numbered {number}.", COUNT_PLAN_UNKNOWN)
    plan = dict(plan)
    rows = ctx.conn.execute(select(stored).where(
        stored.c.company_id == ctx.company_id, stored.c.plan_id == plan["id"]).order_by(
        stored.c.line_no)).mappings().all()
    items = {row["id"]: dict(row) for row in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_([row["item_id"] for row in rows] or [None]))).mappings()} if rows else {}
    lots_table = metadata.tables["stock_lot"]
    lot_ids = [row["lot_id"] for row in rows if row["lot_id"] is not None]
    lots = {row["id"]: dict(row) for row in ctx.conn.execute(select(lots_table).where(
        lots_table.c.company_id == ctx.company_id, lots_table.c.id.in_(lot_ids or [None]))).mappings()} \
        if lot_ids else {}
    lines = [{**dict(row), "item": items[row["item_id"]],
              "lot": lots.get(row["lot_id"]) if row["lot_id"] is not None else None} for row in rows]
    entered = ctx.conn.execute(select(t.voucher.c.number).where(
        t.voucher.c.company_id == ctx.company_id, t.voucher.c.count_plan_id == plan["id"])).scalar_one_or_none()
    return FoundPlan(plan, s.warehouse(ctx, plan["warehouse_id"]), lines, entered)


def _shown_quantity(sh: Shown, value: Decimal) -> str:
    """A quantity figure where the card kinds know it, else the plain figure text."""
    record = getattr(sh, "quantity", None)
    if record is None:
        return fmt_qty(value)
    return record(value)


def preview_count_plan(ctx: Ctx, inp: PlanStockCount) -> Preview:
    draft = plan_count_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Plan a stock count")
    sh.line("Warehouse", draft.warehouse["name"])
    sh.line("Date", f"{draft.date.day} {draft.date:%b %Y}")
    shown = draft.lines if len(draft.lines) <= FOLD_AFTER else draft.lines[:FOLD_SHOW]
    for line in shown:
        sh.line(line.label, f"{_shown_quantity(sh, line.qty)} {line.item['unit']}, "
                            f"{sh.amount(line.value)} {ctx.currency}")
    if len(draft.lines) > FOLD_AFTER:
        rest = draft.lines[FOLD_SHOW:]
        left = sum((line.value for line in rest), ZERO)
        sh.line(f"and {len(rest)} more lines", f"{sh.amount(left)} {ctx.currency}")
    sh.line("Total", f"{sh.amount(draft.total)} {ctx.currency}")
    sh.book("Nothing posts to the books: a plan freezes the books' figures for the count.")
    for entry in draft.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": draft.read_set},
                                       sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def count_plan_read_set(ctx: Ctx, inp: PlanStockCount) -> list[tuple[str, str]]:
    return plan_count_plan(ctx, inp).read_set


def commit_count_plan(ctx: Ctx, inp: PlanStockCount, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    draft = plan_count_plan(ctx, inp, lock=True)
    s.check_fresh(ctx, [], draft.read_set)
    _refuse_open_plan(ctx, draft.warehouse)  # again under the head locks, so two plans never open together
    number = next_number(ctx, "CP", draft.date)
    plans, stored = _plan_tables()
    plan_id = new_id()
    ctx.conn.execute(plans.insert().values(id=plan_id, company_id=ctx.company_id, number=number,
                                           warehouse_id=draft.warehouse["id"], plan_date=draft.date,
                                           created_at=now()))
    for line in draft.lines:
        ctx.conn.execute(stored.insert().values(
            id=new_id(), company_id=ctx.company_id, plan_id=plan_id, line_no=line.number, item_id=line.item["id"],
            lot_id=line.lot["id"] if line.lot is not None else None, currency=ctx.currency,
            expected_qty=fmt_qty(line.qty), expected_value=quantize(line.value, ctx.currency),
            head_seq=line.head_seq))
    count = len(draft.lines)
    word = "line" if count == 1 else "lines"
    return Result(f"Planned the count of {draft.warehouse['name']}: {number}, {count} {word}.",
                  {"number": number}, [str(count)], [])


def find_plan_result(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(
    NAME, "stock", "write", "Plan a stock count of one warehouse, freezing the books' figures for the count.",
    PlanStockCount, preview=preview_count_plan, commit=commit_count_plan,
    find_by_operation_key=find_plan_result, read_set=count_plan_read_set, planned=None, amounts=(),
    moves_money=False)

CONTRACTS = [CONTRACT]
SERVICES: list = []
