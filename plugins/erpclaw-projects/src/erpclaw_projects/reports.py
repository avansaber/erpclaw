"""Job cost from the tagged books and the project's recorded time."""
from __future__ import annotations

from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import canonical, quantize
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of, period_for
from erpclaw_core.plugins import call_service, is_enabled

from . import tables as t
from .contracts.project import _tag, find_project, hours_text
from .contracts.time import TIME_PRECISION, billed_invoice, time_query


def _period(ctx: Ctx, requested) -> Period:
    month = ctx.conn.scalar(select(m.company.c.fiscal_year_start_month).where(m.company.c.id == ctx.company_id))
    if requested is None:
        start, _ = fiscal_year_bounds(fiscal_year_of(ctx.today, month), month)
        return Period(start, ctx.today, "this year")
    try:
        return period_for(requested.kind, ctx.today, month, year=requested.year,
                          start=requested.start, end=requested.end)
    except Refusal as exc:
        if exc.code == "bad_period":
            raise Refusal(exc.message, "invalid_period") from None
        raise


def _figures(ctx: Ctx, project, period: Period) -> dict:
    tag = _tag(ctx, project)
    sums = call_service(ctx, "projects", "reports.account_sums", {
        "from": period.start.isoformat(), "to": period.end.isoformat(), "roots": ["income", "expense"],
        "tag": {"kind": tag["kind"], "value_id": tag["value_id"]},
    })["rows"]
    entry = t.time_entry
    query = time_query(ctx).where(entry.c.project_id == project["id"], entry.c.state == "recorded",
                                  entry.c.date.between(period.start, period.end))
    statuses = {}
    with localcontext(prec=TIME_PRECISION):
        income = sum((Decimal(row["credit"]) - Decimal(row["debit"])
                      for row in sums if row["root"] == "income"), Decimal(0))
        costs = sum((Decimal(row["debit"]) - Decimal(row["credit"])
                     for row in sums if row["root"] == "expense"), Decimal(0))
        recorded = billed = unbilled = unbilled_value = time_cost = Decimal(0)
        for row in ctx.conn.execute(query).mappings():
            hours = Decimal(row["hours"])
            recorded += hours
            time_cost += hours * Decimal(row["cost_rate"])
            if billed_invoice(ctx, row, statuses):
                billed += hours
            elif row["billable"]:
                unbilled += hours
                unbilled_value += hours * Decimal(row["bill_rate"])
        time_cost = quantize(time_cost, ctx.currency)
        amounts = {"income": income, "costs": costs, "books_margin": income - costs,
                   "unbilled_value": quantize(unbilled_value, ctx.currency), "time_cost": time_cost,
                   "margin_after_time": income - costs - time_cost}
        money = {name: canonical(value, ctx.currency) for name, value in amounts.items()}
    row = {"project": project["number"], "name": project["name"], **money, "hours_recorded": hours_text(recorded),
           "hours_billed": hours_text(billed), "hours_unbilled": hours_text(unbilled)}
    left = _without_job(ctx, project, tag, period)
    if left is not None:
        row["without_job"] = left
    return row


def _without_job(ctx: Ctx, project, tag: dict, period: Period) -> dict | None:
    """What the job's customer was invoiced on lines that carry no job, when there is any: the invoices, and the
    total before tax, less credit notes. It adds nothing to the job's figures; the sales app is optional here."""
    if project["customer_id"] is None or not is_enabled(ctx.conn, "sales"):
        return None
    out = call_service(ctx, "projects", "sales.untagged_invoices", {
        "customer_id": project["customer_id"], "kind": tag["kind"],
        "start": period.start.isoformat(), "end": period.end.isoformat()})
    if not out["invoices"]:
        return None
    customer = ctx.conn.scalar(select(m.party.c.name).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == project["customer_id"]))
    return {"customer": customer, "invoices": [row["invoice"] for row in out["invoices"]],
            "total": canonical(Decimal(out["total"]), ctx.currency)}


def build_job_cost(ctx: Ctx, inp) -> Result:
    if not is_enabled(ctx.conn, "reports"):
        raise Refusal("The Reports app is not enabled in these books.", "plugin_not_enabled", plugin="reports")
    period = _period(ctx, inp.period)
    if inp.project is None:
        project = t.project
        query = select(project).where(project.c.company_id == ctx.company_id, project.c.status == "open")
        projects = ctx.conn.execute(query.order_by(project.c.number)).mappings()
    else:
        projects = [find_project(ctx, inp.project)]
    data = [_figures(ctx, row, period) for row in projects]
    shown = Shown(ctx.currency)
    lines = [f"Project job cost from {period.start} to {period.end} ({ctx.currency})."]
    for row in data:
        number, name = row["project"], row["name"]
        income = shown.amount(row["income"], "row", f"{number} income")
        costs = shown.amount(row["costs"], "row", f"{number} costs")
        margin = shown.amount(row["books_margin"], "row", f"{number} margin on the books")
        hours = {field: shown.quantity(row[field], "row", f"{number} {field}") for field in
                 ("hours_recorded", "hours_billed", "hours_unbilled")}
        unbilled = shown.amount(row["unbilled_value"], "row", f"{number} unbilled value")
        cost = shown.amount(row["time_cost"], "row", f"{number} time cost")
        after_time = shown.amount(row["margin_after_time"], "row", f"{number} margin after time cost")
        lines.extend([
            f"{number} {name}",
            f"Income {income}, costs {costs}, margin on the books {margin}.",
            f"{hours['hours_recorded']} h recorded, {hours['hours_billed']} h billed, "
            f"{hours['hours_unbilled']} billable h unbilled worth {unbilled}.",
            f"Time cost (not posted) {cost}, margin after time cost {after_time}.",
        ])
        left = row.get("without_job")
        if left is not None:
            count = len(left["invoices"])
            total = shown.amount(left["total"], "row", f"{number} lines without a job")
            lines.append(f"{count} invoice{'s' if count != 1 else ''} of {left['customer']} "
                         f"{'have' if count != 1 else 'has'} lines without a job: {', '.join(left['invoices'])}, "
                         f"{total} before tax. They are not in these figures.")
    if not data:
        lines.append("There are no open projects.")
    return Result("\n".join(lines), {"report": "project_job_cost", "currency": ctx.currency,
                                    "from": period.start.isoformat(), "to": period.end.isoformat(), "rows": data},
                  amounts=shown.amounts)


JOB_COST = Report("project_job_cost", "Project job cost", build_job_cost)
