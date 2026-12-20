"""The work order traveler: one work order as a numbered document on the documents hub.

This plugin declares the document on the work-order series and builds its model; the hub renders it and serves its
PDF by number. The references name the finished item and its warehouse, the bill of materials revision (or the
lines given by hand), the quantities ordered, completed good and scrapped, and the finished cost so far; the table
lists each component: what one finished unit takes and what the completions consumed. Money stays in the
references, never in the table. An order with operations shows each one as its release froze it (its rate, its
mode, minutes for the order, planned cost, logged time and cost, and absorbed cost) on one more line, with the good
and scrapped units on one line, as a document holds at most six. Operations past the document model's longest
reference line are not cut: the line shows the ones that fit whole and ends with how many more there are. Read only:
the model reads the order's stored rows, never today's rates.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.documents import DocumentModel, Table, TableColumn
from erpclaw_core.money import fmt, fmt_qty

from . import tables as t
from .contracts.work_order import load_order
from .operation_cost import Frozen, Logged, frozen, log_totals, time_logs
from .work_order_cost import ZERO, progress

NAME = KIND = "mfg_work_order_traveler"
SERIES = "WO"
TEMPLATE = "work-order-traveler/1"
FILE_WORD = "Work-Order"
REFERENCE_LENGTH = DocumentModel.model_json_schema()["properties"]["references"]["items"]["maxLength"]
MARKS = {"draft": "Draft", "closed": "Closed", "cancelled": "Cancelled"}
COLUMNS = [TableColumn(key="component", title="Component", width=4),
           TableColumn(key="per_unit", title="Per unit", width=2, align="right"),
           TableColumn(key="consumed", title="Consumed", width=2, align="right"),
           TableColumn(key="unit", title="Unit", width=2)]


class OrderNumber(ServiceModel):
    number: str


def traveler_model(ctx: Ctx, inp: OrderNumber) -> dict:
    """The hub model of one work order by its number; any other number refuses `document_unknown`."""
    shown = inp.number.strip()
    w = t.work_order
    row = ctx.conn.execute(select(w).where(w.c.company_id == ctx.company_id, w.c.number == shown.upper())
                           ).mappings().first()
    if row is None:
        raise Refusal(f"I can't find document '{shown}'.", "document_unknown")
    order = load_order(ctx, dict(row))
    done = progress(ctx, row["id"])
    unit = order.item["unit"]
    rows = []
    for ln in order.lines:
        item = _component(ctx, ln["component_item_id"])
        rows.append({"component": item["name"], "per_unit": ln["qty"],
                     "consumed": fmt_qty(done.consumed.get(item["id"], ZERO)), "unit": item["unit"]})
    operations = frozen(ctx, row["id"])
    logged = log_totals(time_logs(ctx, row["id"]))
    made = [f"Completed good: {fmt_qty(done.good)} {unit}", f"Scrapped: {fmt_qty(done.scrapped)} {unit}"]
    if operations:
        made = [f"Completed good: {fmt_qty(done.good)} {unit}, scrapped: {fmt_qty(done.scrapped)} {unit}"]
    cost = f"Finished cost so far: {fmt(done.value, ctx.currency)} {ctx.currency}"
    reference = _tracking_reference(cost, done.completions)
    references = [f"Finished item: {order.item['name']}, into {order.warehouse['name']}",
                  f"Bill of materials: {order.bom()}",
                  f"Ordered: {fmt_qty(order.qty)} {unit}", *made,
                  reference]
    if operations:
        references.append(_operations_line(operations, ctx.currency, logged))
    return DocumentModel(kind=KIND, template=TEMPLATE, title="Work order traveler", number=order.number,
                         date=order.row["order_date"], currency=ctx.currency, file_word=FILE_WORD,
                         mark=MARKS.get(order.row["status"]), references=references,
                         table=Table(columns=COLUMNS, rows=rows), closing=False).model_dump(mode="json")


def _tracking_reference(cost: str, completions) -> str:
    prefix = cost + "; finished tracking: "
    visible = []
    used = len(prefix)
    omitted = 0
    for receipt in completions:
        if receipt["lot"] is None and receipt["serial"] is None:
            continue
        if omitted:
            omitted += 1
            continue
        marks = [f"{kind} {receipt[kind]}" for kind in ("lot", "serial") if receipt[kind] is not None]
        entry = f"{receipt['completion_no']}. " + ", ".join(marks)
        length = len(entry) + (2 if visible else 0)
        if used + length <= REFERENCE_LENGTH:
            visible.append(entry)
            used += length
        else:
            omitted = 1
    if omitted:
        while visible and used + len(f"; {omitted} more") > REFERENCE_LENGTH:
            used -= len(visible.pop()) + (2 if visible else 0)
            omitted += 1
        visible.append(f"{omitted} more")
    return prefix + "; ".join(visible) if visible else cost


def _operations_line(operations: list[Frozen], cur: str, logged: dict[str, Logged]) -> str:
    """Show as many whole operation summaries as the reference line holds."""
    said = []
    for op in operations:
        once = " once per order" if op.fixed_time else ""
        log = logged.get(op.id, Logged())
        remaining = log.cost - op.absorbed
        left = f", {fmt(remaining, cur)} {cur} unabsorbed" if op.mode == "actual" and remaining else ""
        said.append(f"{op.sequence}. {op.operation} on {op.work_center}, {op.mode}, "
                    f"{fmt(op.hour_rate, cur)} {cur} an hour, "
                    f"{fmt_qty(op.minutes)} minutes{once}, {fmt(op.planned, cur)} {cur} planned, "
                    f"{fmt_qty(log.minutes)} minutes logged, {fmt(log.cost, cur)} {cur} logged, "
                    f"{fmt(op.absorbed, cur)} {cur} absorbed{left}")
    for shown in range(len(said), 0, -1):
        rest = len(said) - shown
        text = "Operations: " + "; ".join(said[:shown]) + (f", and {rest} more" if rest else "")
        if len(text) <= REFERENCE_LENGTH:
            return text
    return f"Operations: {len(said)}, too long to show"  # one operation's names and figures always fit


def _component(ctx: Ctx, item_id: str) -> dict:
    return dict(ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id,
                                                      m.item.c.id == item_id)).mappings().one())


SERVICE = Service(NAME, "read", OrderNumber, DocumentModel, traveler_model)
DOCUMENT = DocumentDecl(kind=KIND, series=SERIES, model=NAME)
