"""Record and display the spends approved over their budgets."""
from datetime import date as Date
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel, Shown
from erpclaw_core.money import canonical

from .tables import budget, budget_warning


def record_warning(ctx, approval_id, key, saved, period, document, over):
    amount = canonical(over, ctx.currency)
    warning = budget_warning
    arbiter = [warning.c.company_id, warning.c.operation_key, warning.c.budget_id, warning.c.period_id]
    statement = dialect.insert_on_conflict_do_nothing(ctx, warning, index_elements=arbiter).values(
        id=new_id(), company_id=ctx.company_id, budget_id=saved.id, period_id=period["id"], document=document,
        operation_key=key, amount_over=amount, actor=ctx.actor, created_at=now())
    wrote = ctx.conn.execute(statement.returning(warning.c.id)).scalar_one_or_none()
    if wrote is not None:
        audit(ctx, "budget_warning", "budget_warning", wrote, approval_id=approval_id,
              detail={"budget": saved.number, "document": document, "amount_over": amount})


class DueWorkIn(ServiceModel):
    date: Date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_work(ctx: Ctx, inp) -> dict:
    w = budget_warning
    end = now()
    if inp.date is not None and inp.date != ctx.today:
        end = datetime.combine(inp.date + timedelta(days=1), time.min,
                               tzinfo=ZoneInfo(ctx.extra.get("time_zone") or "UTC"))
    # One spend leaves a row for each budget and month it goes over; its operation key is the same on all of them.
    count = ctx.conn.execute(select(func.count(w.c.operation_key.distinct())).where(
        w.c.company_id == ctx.company_id, w.c.created_at >= end - timedelta(days=1),
        w.c.created_at <= end)).scalar_one()
    if not count:
        summary = ""
    elif count == 1:
        summary = "1 spend went over its budget."
    else:
        summary = f"{count} spends went over their budgets."
    return {"count": count, "summary": summary}


def list_warnings(ctx: Ctx, inp) -> Result:
    w = budget_warning
    query = (select(budget.c.number.label("budget"), w.c.document, w.c.amount_over, w.c.actor, w.c.created_at)
             .join(budget, (budget.c.id == w.c.budget_id) & (budget.c.company_id == w.c.company_id))
             .where(w.c.company_id == ctx.company_id).order_by(w.c.created_at.desc(), w.c.id.desc()).limit(50))
    shown = Shown(ctx.currency)
    rows, lines = [], []
    for row in ctx.conn.execute(query).mappings():
        item = {**row, "created_at": row["created_at"].isoformat()}
        amount = shown.amount(row["amount_over"], "amount_over", row["document"])
        lines.append(f"{row['budget']} · {row['document']} · {amount} {ctx.currency} over budget · "
                     f"{row['actor']} · {item['created_at']}")
        rows.append(item)
    return Result("\n".join(lines) or "There are no budget warnings.", {"rows": rows}, amounts=shown.amounts)


DUE = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work)
LIST_WARNINGS = Contract("list_budget_warnings", "budgets", "read", "List the latest approved budget warnings.",
                         Input, run=list_warnings, amounts=("amount_over",))
