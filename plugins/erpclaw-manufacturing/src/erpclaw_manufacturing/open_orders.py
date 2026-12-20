"""The open work orders report, offered through `get_report` by the report declaration.

`mfg_open_orders` lists the work orders neither closed nor cancelled, oldest first, each with its finished item and
warehouse, its state, the quantities ordered, completed good, scrapped and remaining (ordered less good: scrap
does not count toward an order), and its operation cost: planned at its release and absorbed so far by its
completions, with the logged cost of actual operations. It reads this plugin's stored rows, and the warehouse
names stock lists: nothing posts and nothing is stored. The report shows the orders as they stand today, so a
period or a past `as_of` is refused.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result
from erpclaw_core.declarations import Report
from erpclaw_core.money import fmt, fmt_qty

from . import tables as t
from .contracts.work_order import load_order
from .operation_cost import ZERO, frozen, log_totals, money, time_logs
from .work_order_cost import progress

REPORT_NAME = "mfg_open_orders"
OPEN = ("draft", "released")
TEXT_ROWS = 50


def _today_only(ctx: Ctx, inp) -> None:
    if getattr(inp, "period", None) is not None:
        raise Refusal("This report shows the work orders as they stand today.", "report_date_unsupported",
                      field="period")
    as_of = getattr(inp, "as_of", None)
    if as_of is not None and as_of < ctx.today:
        raise Refusal("This report shows the work orders as they stand today.", "report_date_unsupported",
                      field="as_of")


def build_open_orders(ctx: Ctx, inp) -> Result:
    """Each open order's row: ordered, completed good, scrapped and remaining, by order date and number."""
    _today_only(ctx, inp)
    w = t.work_order
    found = [dict(r) for r in ctx.conn.execute(select(w).where(
        w.c.company_id == ctx.company_id, w.c.status.in_(OPEN)).order_by(w.c.order_date, w.c.number)).mappings()]
    rows = []
    for row in found:
        order = load_order(ctx, row)
        done = progress(ctx, row["id"])
        operations = frozen(ctx, row["id"])
        logs = log_totals(time_logs(ctx, row["id"]))
        planned = sum((op.planned for op in operations), ZERO)
        logged = sum((logs[op.id].cost for op in operations if op.mode == "actual" and op.id in logs), ZERO)
        absorbed = sum((op.absorbed for op in operations), ZERO)
        rows.append({"order": order.number, "item": order.item["name"], "warehouse": order.warehouse["name"],
                     "status": row["status"], "ordered": fmt_qty(order.qty), "completed": fmt_qty(done.good),
                     "scrapped": fmt_qty(done.scrapped), "remaining": fmt_qty(order.qty - done.good),
                     "operations_planned": money(planned, ctx.currency),
                     "operations_logged": money(logged, ctx.currency),
                     "operations_absorbed": money(absorbed, ctx.currency),
                     "unit": order.item["unit"], "order_date": row["order_date"], "has_operations": bool(operations)})
    if not rows:
        text = "Open work orders: none."
    else:
        lines = [f"Open work orders: {len(rows)}."]
        for r in rows[:TEXT_ROWS]:
            said = (f"  {r['order']}  {r['order_date']:%d %b %Y}  {r['item']} into {r['warehouse']}  "
                    f"{r['status']}  ordered {r['ordered']}, completed {r['completed']}, scrapped "
                    f"{r['scrapped']}, remaining {r['remaining']} {r['unit']}")
            if r["has_operations"]:
                said += (f"; operations {fmt(Decimal(r['operations_planned']), ctx.currency)} {ctx.currency} planned, "
                         f"{fmt(Decimal(r['operations_logged']), ctx.currency)} {ctx.currency} actual logged, "
                         f"{fmt(Decimal(r['operations_absorbed']), ctx.currency)} {ctx.currency} absorbed")
            lines.append(said)
        if len(rows) > TEXT_ROWS:
            lines.append(f"  ... and {len(rows) - TEXT_ROWS} more.")
        text = "\n".join(lines)
    data = {"report": REPORT_NAME, "count": len(rows),
            "rows": [{k: v for k, v in r.items() if k not in ("unit", "order_date", "has_operations")} for r in rows]}
    return Result(text, data)


REPORTS = [Report(REPORT_NAME, "Open work orders: ordered, completed and remaining", build_open_orders)]
