"""Record and cancel time, and read its exact hours and saved rates."""
from __future__ import annotations

from datetime import date as Day
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, create_model
from sqlalchemy import and_, select

from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import CARD_VALUE_MAX, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import PLAIN
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.textkey import text_key

from .. import tables as t
from .project import ProjectInput, find_project, hours_text, open_project, rate, show_rates
from .task import find_task


class RecordTime(ProjectInput):
    date: Day = Field(description="The date the work took place, through today.")
    hours: str = Field(description="Exact hours as decimal text, more than 0 and at most 24.")
    task: str | None = Field(default=None, min_length=1, max_length=100, description="Task name in the project, if named.")
    bill_rate: str | None = Field(default=None, description="Bill rate per hour as exact decimal text, if overriding.")
    cost_rate: str | None = Field(default=None, description="Cost rate per hour as exact decimal text, if overriding.")
    billable: bool = Field(default=True, description="False if the work is not billable.")
    note: str | None = Field(default=None, max_length=500, description="Optional note about the work.")


def _hours(value: str) -> Decimal:
    if len(value) <= CARD_VALUE_MAX and PLAIN.fullmatch(value):
        hours = Decimal(value)
        if 0 < hours <= 24:
            return hours
    raise Refusal("Hours must be more than 0 and at most 24.", "proj_bad_hours", field="hours")


def _plan_record(ctx: Ctx, inp: RecordTime) -> tuple[dict, dict | None, Decimal, str, str]:
    project = open_project(ctx, inp.project)
    if inp.date > ctx.today:
        raise Refusal("Time cannot be recorded for a day after today.", "proj_future_date", field="date")
    hours = _hours(inp.hours)
    task = find_task(ctx, project, inp.task) if inp.task is not None else None
    bill = rate(ctx, inp.bill_rate, "bill_rate") if inp.bill_rate is not None else project["bill_rate"]
    cost = rate(ctx, inp.cost_rate, "cost_rate") if inp.cost_rate is not None else project["cost_rate"]
    return project, task, hours, bill, cost


def _show_entry(shown: Shown, project: str, task: str | None, day: Day, hours: str,
                bill_rate: str, cost_rate: str) -> None:
    shown.line("Project", project)
    shown.line("Task", task or "None")
    shown.line("Date", day.isoformat())
    shown.line("Hours", shown.quantity(hours))
    show_rates(shown, bill_rate, cost_rate)


def preview_record(ctx: Ctx, inp: RecordTime) -> Preview:
    project, task, hours, bill, cost = _plan_record(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Record time")
    _show_entry(shown, f"{project['number']} {project['name']}", task["name"] if task else None,
                inp.date, hours_text(hours), bill, cost)
    shown.line("Billable", "Yes" if inp.billable else "No")
    if inp.note:
        shown.line("Note", inp.note)
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(project["id"], task["id"] if task else None, ctx.today))


def read_set_record(ctx: Ctx, inp: RecordTime) -> list[tuple[str, str]]:
    project, task, _, _, _ = _plan_record(ctx, inp)
    rows = [("proj_project", project["id"])]
    if task is not None:
        rows.append(("proj_task", task["id"]))
    return rows


def commit_record(ctx: Ctx, inp: RecordTime, key: str) -> Result:
    project, task, hours, bill, cost = _plan_record(ctx, inp)
    # The entry's work date can belong to a closed period. Its number is issued today.
    number = next_number(ctx, "TE", ctx.today)
    entry = {"id": new_id(), "company_id": ctx.company_id, "number": number,
             "project_id": project["id"], "task_id": task["id"] if task else None, "date": inp.date,
             "hours": hours_text(hours), "bill_rate": bill, "cost_rate": cost, "billable": inp.billable,
             "note": inp.note, "state": "recorded"}
    ctx.conn.execute(t.time_entry.insert().values(**entry))
    audit(ctx, "record_time", "project_time", entry["id"], detail={"number": number, "project": project["number"]})
    return Result(f"Recorded time entry {number} for project {project['name']}.",
                  _entry_data(entry, project["name"], task["name"] if task else None))


ListTime = create_model(
    "ListTime", __base__=Input,
    project=(str | None, Field(default=None, min_length=1, max_length=40, description="Project number or name.")),
    task=(str | None, Field(default=None, min_length=1, max_length=100, description="Task name.")),
    billable=(bool | None, Field(default=None, description="True for billable, false for nonbillable, else all.")),
    state=(Literal["unbilled", "billed", "all"], Field(default="all", description="Which time entries to show.")),
    **{"from": (Day | None, Field(default=None, description="First work date, inclusive.")),
       "to": (Day | None, Field(default=None, description="Last work date, inclusive."))},
)


TIME_PRECISION = CARD_VALUE_MAX + 60  # The full hours field, a money rate and room for the sum.


def time_query(ctx: Ctx):
    entry, project, task, billing = t.time_entry, t.project, t.task, t.billing
    return (select(entry, project.c.name.label("project_name"), task.c.name.label("task_name"),
                   billing.c.invoice_id, billing.c.invoice_number)
            .join(project, and_(project.c.company_id == entry.c.company_id, project.c.id == entry.c.project_id))
            .outerjoin(task, and_(task.c.company_id == entry.c.company_id, task.c.project_id == entry.c.project_id,
                                  task.c.id == entry.c.task_id))
            .outerjoin(billing, and_(billing.c.company_id == entry.c.company_id,
                                    billing.c.project_id == entry.c.project_id, billing.c.id == entry.c.billing_id))
            .where(entry.c.company_id == ctx.company_id))


def require_sales(ctx: Ctx) -> None:
    if not is_enabled(ctx.conn, "sales"):
        raise Refusal("The Sales app is not enabled in these books.", "plugin_not_enabled", plugin="sales")


def invoice_status(ctx: Ctx, invoice_id: str, statuses: dict[str, str]) -> str:
    if invoice_id not in statuses:
        require_sales(ctx)
        state = call_service(ctx, "projects", "sales.invoice_state", {"invoice_id": invoice_id})
        statuses[invoice_id] = state["status"]
    return statuses[invoice_id]


def billed_invoice(ctx: Ctx, row, statuses: dict[str, str]) -> str | None:
    if row["state"] == "recorded" and row["invoice_id"] is not None:
        if invoice_status(ctx, row["invoice_id"], statuses) != "cancelled":
            return row["invoice_number"]
    return None


def _entry_data(row: dict, project: str, task: str | None, invoice: str | None = None) -> dict:
    data = {"number": row["number"], "date": row["date"].isoformat(), "project": project, "task": task,
            "hours": row["hours"], "bill_rate": row["bill_rate"], "cost_rate": row["cost_rate"],
            "billable": row["billable"], "state": "billed" if invoice else row["state"]}
    if invoice:
        data["invoice"] = invoice
    return data


def run_list(ctx: Ctx, inp: ListTime) -> Result:
    entry = t.time_entry
    start, end = getattr(inp, "from"), inp.to
    if start is not None and end is not None and end < start:
        raise Refusal("The end date is before the start date.", "invalid_period")
    query = time_query(ctx)
    if inp.project is not None:
        query = query.where(entry.c.project_id == find_project(ctx, inp.project)["id"])
    if inp.task is not None:
        query = query.where(t.task.c.name_key == text_key(inp.task))
    if start is not None:
        query = query.where(entry.c.date >= start)
    if end is not None:
        query = query.where(entry.c.date <= end)
    if inp.billable is not None:
        query = query.where(entry.c.billable == inp.billable)
    if inp.state != "all":
        query = query.where(entry.c.state == "recorded")
    if inp.state == "billed":
        query = query.where(entry.c.billing_id.is_not(None))

    data, statuses = [], {}
    count, hours = 0, Decimal(0)
    rows = ctx.conn.execute(query.order_by(entry.c.date, entry.c.number)).mappings()
    with localcontext(prec=TIME_PRECISION):
        for row in rows:
            invoice = billed_invoice(ctx, row, statuses)
            if inp.state != "all" and bool(invoice) != (inp.state == "billed"):
                continue
            count += 1
            if row["state"] == "recorded":
                hours += Decimal(row["hours"])
            if len(data) < 100:
                data.append(_entry_data(row, row["project_name"], row["task_name"], invoice))
    total = hours_text(hours)
    shown = Shown(ctx.currency)
    lines = [f"Time entries: {count}. Hours: {shown.quantity(total, 'hours')}."]
    for row in data:
        number = row["number"]
        hours = shown.quantity(row["hours"], "entry_hours", number)
        bill = shown.amount(row["bill_rate"], "bill_rate", number)
        cost = shown.amount(row["cost_rate"], "cost_rate", number)
        name = f"{row['project']} / {row['task']}" if row["task"] else row["project"]
        status = f"billed on {row['invoice']}" if "invoice" in row else row["state"]
        lines.append(f"{number} {row['date']} {name}, {hours} h, bill {bill} {ctx.currency}/h, "
                     f"cost {cost} {ctx.currency}/h, {status}.")
    return Result("\n".join(lines), {"count": count, "hours": total, "entries": data}, amounts=shown.amounts)


class CancelTime(Input):
    entry: str = Field(min_length=1, max_length=40, description="The time entry's TE number.")


def _find_cancellable(ctx: Ctx, inp: CancelTime) -> dict:
    entry = t.time_entry
    number = inp.entry.upper()
    row = ctx.conn.execute(time_query(ctx).where(entry.c.number == number)).mappings().one_or_none()
    if row is None:
        raise Refusal(f"There is no time entry {inp.entry}.", "proj_time_unknown", field="entry")
    if row["state"] == "cancelled":
        raise Refusal(f"Time entry {number} is already cancelled.", "proj_time_cancelled", field="entry")
    invoice = billed_invoice(ctx, row, {})
    if invoice is not None:
        raise Refusal(f"Time entry {number} is billed on invoice {invoice}; cancel that invoice in sales first.",
                      "proj_time_billed", field="entry")
    return dict(row)


def preview_cancel(ctx: Ctx, inp: CancelTime) -> Preview:
    row = _find_cancellable(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Cancel time")
    shown.line("Time entry", row["number"])
    _show_entry(shown, row["project_name"], row["task_name"], row["date"], row["hours"],
                row["bill_rate"], row["cost_rate"])
    shown.line("Cancel on", ctx.today.isoformat())
    shown.book("These hours leave the totals. Nothing is posted.")
    return Preview(shown.card(), state_token(row["id"], ctx.today))


def read_set_cancel(ctx: Ctx, inp: CancelTime) -> list[tuple[str, str]]:
    row = _find_cancellable(ctx, inp)
    rows = [("proj_time", row["id"]), ("proj_project", row["project_id"])]
    if row["task_id"] is not None:
        rows.append(("proj_task", row["task_id"]))
    return rows


def commit_cancel(ctx: Ctx, inp: CancelTime, key: str) -> Result:
    row = _find_cancellable(ctx, inp)
    entry = t.time_entry
    ctx.conn.execute(entry.update().where(entry.c.company_id == ctx.company_id, entry.c.id == row["id"]).values(
        state="cancelled", cancelled_on=ctx.today, cancelled_by=ctx.actor))
    audit(ctx, "cancel_time", "project_time", row["id"], detail={"number": row["number"]})
    return Result(f"Cancelled time entry {row['number']}.",
                  {"number": row["number"], "state": "cancelled", "cancelled_on": ctx.today.isoformat(),
                   "cancelled_by": ctx.actor})


CONTRACTS = [
    WriteContract("record_time", "projects", "write", "Record time on a project at a bill and a cost rate.", RecordTime,
                  preview=preview_record, commit=commit_record, read_set=read_set_record,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="record_time"),
                  moves_money=False, policy_class="ask"),
    Contract("list_time", "projects", "read", "List time entries in date order and total the hours that match.",
             ListTime, run=run_list, amounts=("hours", "entry_hours", "bill_rate", "cost_rate")),
    WriteContract("cancel_time", "projects", "write", "Cancel a recorded time entry by its TE number.", CancelTime,
                  preview=preview_cancel, commit=commit_cancel, read_set=read_set_cancel,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="cancel_time"),
                  moves_money=False, policy_class="ask"),
]
