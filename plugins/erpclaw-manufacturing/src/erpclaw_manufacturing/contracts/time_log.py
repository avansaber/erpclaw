"""Record and read the time and good units of a released work order's frozen operations."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import Field, StrictInt
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import MoneyError, fmt_qty, to_amount
from erpclaw_core.textkey import text_key

from .. import tables as t
from ..operation_cost import Frozen, Logged, frozen, log_totals, money, time_logs
from ..operation_price import operation_cost
from ..work_order_cost import progress
from .kit import _token
from .operation import minutes
from .work_order import OrderRef, find_order, quantity


class OperationLine(Input):
    line: StrictInt = Field(gt=0, description="The frozen line number from an operation choice.")


class RecordTimeLog(OrderRef):
    operation: StrictInt | Annotated[str, Field(min_length=1, max_length=100)] | OperationLine = Field(
        description="The frozen operation by sequence number, name, or the line given in a choice.")
    minutes: str = Field(max_length=40, description="Minutes run, as exact text.")
    good: str = Field(max_length=40, description="Good units logged, as exact text.")


def _label(sequence, operation, work_center, line_no):
    return f"{sequence}. {operation} on {work_center} (line {line_no})"


def _operation(operations: list[Frozen], said: int | str | OperationLine, number: str) -> Frozen:
    if isinstance(said, OperationLine):
        matches = [op for op in operations if op.line_no == said.line]
        said = f"line {said.line}"
    elif isinstance(said, int):
        matches = [op for op in operations if op.sequence == said]
    else:
        key = text_key(said)
        matches = [op for op in operations if op.operation == said]
        if not matches:
            matches = [op for op in operations if text_key(op.operation) == key]
        if not matches and said.isascii() and said.isdecimal():
            matches = [op for op in operations if op.sequence == int(said)]
    if not matches:
        raise Refusal(f"Work order {number} has no operation '{said}'.", "mfg_operation_unknown")
    if len(matches) > 1:
        choices = [{"label": _label(op.sequence, op.operation, op.work_center, op.line_no),
                    "ref": {"operation": {"line": op.line_no}}} for op in matches]
        raise Refusal(f"More than one operation on work order {number} matches '{said}'.",
                      "mfg_operation_ambiguous", field="operation", choices=choices)
    return matches[0]


@dataclass
class LogPlan:
    number: str
    operation: Frozen
    values: dict
    total: Logged
    late: bool
    read_set: list[tuple[str, str]]


def _plan(ctx: Ctx, inp: RecordTimeLog) -> LogPlan:
    order = find_order(ctx, inp.order)
    number, status, order_id = order.number, order.row["status"], order.row["id"]
    if status == "draft":
        raise Refusal(f"Work order {number} is not released; release it first.", "mfg_not_released", number=number)
    if status == "cancelled":
        raise Refusal(f"Work order {number} is cancelled; time cannot be logged on it.", "mfg_order_cancelled",
                      number=number)
    op = _operation(frozen(ctx, order_id), inp.operation, number)
    ran = Decimal(minutes(inp.minutes))
    good = quantity(inp.good, "good")
    rows = time_logs(ctx, order_id)
    prior = log_totals(rows).get(op.id, Logged())
    left = order.qty - prior.good
    if good > left:
        raise Refusal(f"Only {fmt_qty(left)} more good units can be logged on work order {number}.",
                      "mfg_log_too_many", left=fmt_qty(left), number=number)
    cost = operation_cost(op.hour_rate, ran, ctx.currency)
    total = Logged(prior.minutes + ran, prior.good + good, prior.cost + cost)
    # An actual operation can put its whole logged total into a single posting line.
    try:
        to_amount(total.cost, ctx.currency)
    except MoneyError:
        raise Refusal("The operation's total logged cost would be too large.", "mfg_log_cost_too_large",
                      field="minutes") from None
    done = progress(ctx, order_id)
    read_set = sorted({("mfg_work_order", order_id), *op.read_rows,
                       *(("mfg_work_order_completion", r["id"]) for r in done.completions),
                       *(("mfg_time_log", r["id"]) for r in rows)})
    values = {"company_id": ctx.company_id, "order_id": order_id, "operation_id": op.id,
              "log_no": len(rows) + 1, "minutes": fmt_qty(ran), "good": fmt_qty(good),
              "cost": money(cost, ctx.currency)}
    return LogPlan(number, op, values, total, status == "closed" or done.good >= order.qty, read_set)


def preview(ctx: Ctx, inp: RecordTimeLog) -> Preview:
    plan = _plan(ctx, inp)
    op, values, total = plan.operation, plan.values, plan.total
    sh = Shown(ctx.currency)
    sh.title("Log operation time")
    sh.line("Work order", plan.number)
    sh.line("Operation", _label(op.sequence, op.operation, op.work_center, op.line_no))
    sh.line("Mode", op.mode)
    sh.line("Frozen rate", f"{sh.amount(op.hour_rate)} {ctx.currency} an hour")
    sh.line("Minutes", sh.quantity(values["minutes"]))
    sh.line("Good units", sh.quantity(values["good"]))
    sh.line("Logged cost", f"{sh.amount(values['cost'])} {ctx.currency}")
    sh.line("Total minutes", sh.quantity(fmt_qty(total.minutes)))
    sh.line("Total good units", sh.quantity(fmt_qty(total.good)))
    sh.line("Total logged cost", f"{sh.amount(total.cost)} {ctx.currency}")
    if plan.late:
        sh.warning("This cost stays in the work center's account and will not enter finished cost.")
    elif op.mode == "planned":
        sh.warning("This operation uses planned cost for finished goods.")
    sh.book("Logging time moves no stock and posts nothing.")
    card = sh.card()
    return Preview(card, _token(card, plan.read_set))


def read_set(ctx: Ctx, inp: RecordTimeLog) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def _log_query(ctx: Ctx):
    x, w, op, wc = t.time_log, t.work_order, t.work_order_operation, t.work_center
    return (select(x, w.c.number, op.c.sequence, op.c.operation, op.c.line_no, op.c.mode,
                   op.c.work_center_id, wc.c.name.label("work_center"))
            .join(w, w.c.id == x.c.order_id).join(op, op.c.id == x.c.operation_id)
            .join(wc, wc.c.id == op.c.work_center_id).where(x.c.company_id == ctx.company_id))


def _identity(row) -> dict:
    return {k: row[k] for k in ("sequence", "operation", "work_center", "line_no")}


def _data(row) -> dict:
    return {"log": row["log_no"], **_identity(row), "operation_id": row["operation_id"],
            "work_center_id": row["work_center_id"], "minutes": row["minutes"], "good": row["good"],
            "cost": row["cost"]}


def by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(_log_query(ctx).where(t.time_log.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    data = {"order": row["number"], **_data(row)}
    sh = Shown(ctx.currency)
    label = _label(**_identity(row))
    cost = sh.amount(data["cost"], "cost", of=label)
    text = (f"Logged {data['minutes']} minutes and {data['good']} good units for {label} "
            f"on work order {data['order']}, at {cost} {ctx.currency}.")
    return Result(text, data, [cost], sh.amounts)


def commit(ctx: Ctx, inp: RecordTimeLog, key: str) -> Result:
    saved = by_key(ctx, key)
    if saved is not None:
        return saved
    plan = _plan(ctx, inp)
    ctx.conn.execute(t.time_log.insert().values(id=new_id(), operation_key=key, **plan.values))
    return by_key(ctx, key)


def listed(ctx: Ctx, inp: OrderRef) -> Result:
    order = find_order(ctx, inp.order)
    x = t.time_log
    rows = ctx.conn.execute(_log_query(ctx).where(x.c.order_id == order.row["id"])
                            .order_by(x.c.log_no)).mappings().all()
    totals = log_totals(rows)
    data = []
    sh = Shown(ctx.currency)
    lines = [f"Time logs for work order {order.number}."]
    operations = {}
    for row in rows:
        operations[row["line_no"]] = row
        data.append(_data(row))
        label = _label(**_identity(row))
        cost = sh.amount(row["cost"], "cost", of=label)
        lines.append(f"{label}: {row['minutes']} minutes, {row['good']} good, {cost} {ctx.currency}.")
    summary = []
    for line_no in sorted(operations):
        row = operations[line_no]
        total = totals[row["operation_id"]]
        ran, good = fmt_qty(total.minutes), fmt_qty(total.good)
        identity = _identity(row)
        summary.append({**identity, "operation_id": row["operation_id"], "work_center_id": row["work_center_id"],
                        "mode": row["mode"], "minutes": ran, "good": good, "cost": money(total.cost, ctx.currency)})
        label = _label(**identity)
        cost = sh.amount(total.cost, "total_cost", of=label)
        lines.append(f"{label} total: {ran} minutes, {good} good, {cost} {ctx.currency}.")
    if not rows:
        lines.append("No time logs.")
    return Result("\n".join(lines), {"order": order.number, "logs": data, "totals": summary}, amounts=sh.amounts)


CONTRACTS = [
    WriteContract("record_time_log", "manufacturing", "write",
                  "Log machine and overhead time and good units for an operation on a released work order.",
                  RecordTimeLog, preview=preview, commit=commit, find_by_operation_key=by_key, read_set=read_set,
                  amounts=("cost",), moves_money=False, policy_class="ask",
                  no_date_reason={"en": "logging operation time posts nothing."}),
    Contract("list_time_logs", "manufacturing", "read",
             "List a work order's operation time logs and totals for minutes, good units and logged cost.",
             OrderRef, run=listed, amounts=("cost", "total_cost")),
]
