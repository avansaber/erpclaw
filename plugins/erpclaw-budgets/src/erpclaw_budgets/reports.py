"""Compare monthly budgets with the posted activity in their fiscal periods."""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import canonical
from erpclaw_core.plugins import call_service

from .read import saved_budgets

SHARE_TEXT = Decimal("0.0001")  # the text rounds the share; the data keeps it exact


def _sums(ctx, ids, start, end, tag):
    try:
        result = call_service(ctx, "budgets", "reports.account_sums", {
            "account_ids": ids, "from": start.isoformat(), "to": end.isoformat(), "tag_value_id": tag})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            raise Refusal("The Reports app is not enabled in these books.", exc.code, plugin="reports") from None
        raise
    return {row["requested_id"]: Decimal(row["debit"]) - Decimal(row["credit"]) for row in result["rows"]}


def _figures(ctx, budget, actual):
    return {"budget": canonical(budget, ctx.currency), "actual": canonical(actual, ctx.currency),
            "left": canonical(budget - actual, ctx.currency),
            "share_spent": format(actual / budget, "f") if budget else None}


def _rows(ctx):
    saved = saved_budgets(ctx)
    if not saved:
        _sums(ctx, [], ctx.today, ctx.today, None)
        return []
    scopes = defaultdict(list)
    for b in saved:
        scopes[b.year["id"], b.tag["id"] if b.tag else None].append(b)
    fp = m.fiscal_period
    periods = defaultdict(list)
    year_ids = {b.year["id"] for b in saved}
    query = select(fp).where(fp.c.company_id == ctx.company_id, fp.c.fiscal_year_id.in_(year_ids))
    for period in ctx.conn.execute(query.order_by(fp.c.period_no)).mappings():
        periods[period["fiscal_year_id"]].append(period)
    rows = {b.id: {**b.summary(ctx.currency), "months": []} for b in saved}
    for (year, tag), budgets in scopes.items():
        accounts = sorted({b.account["id"] for b in budgets})
        for period in periods[year]:
            start, end, month = period["start_date"], period["end_date"], period["period_no"]
            actuals = _sums(ctx, accounts, start, end, tag)
            for b in budgets:
                figures = _figures(ctx, b.months[month - 1], actuals[b.account["id"]])
                rows[b.id]["months"].append({"month": month, "from": start.isoformat(), "to": end.isoformat(), **figures})
    for b in saved:
        row = rows[b.id]
        actual = sum(Decimal(month["actual"]) for month in row["months"])
        row["totals"] = _figures(ctx, sum(b.months), actual)
    return list(rows.values())


def build(ctx, inp):
    rows = _rows(ctx)
    shown = Shown(ctx.currency)
    lines = [f"Budget against actual in {ctx.currency}. A bill counts on its posting date and a reversal "
             "counts in the month of its own posting date."]
    for row in rows:
        scope = f" ({row['tag']})" if row["tag"] else ""
        state = " (archived)" if row["archived"] else ""
        lines.append(f"{row['number']}{state} · {row['account']}{scope} · {row['year']}")
        periods = [(month["from"][:7], month) for month in row["months"]]
        periods.append(("Year", row["totals"]))
        for label, figures in periods:
            budget, actual, left = (shown.amount(figures[key], "row", f"{row['number']} {label} {key}")
                                    for key in ("budget", "actual", "left"))
            share = figures["share_spent"]
            if share is not None:
                share = shown.quantity(Decimal(share).quantize(SHARE_TEXT).normalize(), "row",
                                       f"{row['number']} {label} share spent")
            lines.append(f"{label} · budget {budget} · actual {actual} · left {left} · share spent {share or '—'}")
    if not rows:
        lines.append("There are no budgets.")
    return Result("\n".join(lines), {"report": "budget_against_actual", "currency": ctx.currency, "rows": rows},
                  amounts=shown.amounts)


REPORT = Report("budget_against_actual", "Budget against actual", build)
ACTUAL = Contract(REPORT.name, "budgets", "read", "Compare each budget with the posted spending by month and year.",
                  Input, run=build, amounts=("row",))
