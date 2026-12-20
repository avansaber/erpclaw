"""What an operation costs: its work center's hour rate times its minutes over 60, exact until one rounding, half-up,
at the books currency's scale.

The rate is the work center's own, today: a bill of materials stores the work center, the minutes and the
fixed-time flag of each operation, never a rate, so its read prices each operation at the rate of the day it is
read. A fixed-time operation is priced once for the order and is never part of a cost for one unit.
"""
from __future__ import annotations

from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.money import quantize

from . import tables as t

MINUTES_AN_HOUR = Decimal(60)


def operation_cost(rate: Decimal | str, minutes: Decimal | str, currency: str) -> Decimal:
    """rate x minutes / 60, exact before its one rounding (half-up, at the currency's scale)."""
    with localcontext() as context:
        context.prec = 60
        return quantize(Decimal(rate) * Decimal(minutes) / MINUTES_AN_HOUR, currency)


def revision_operations(ctx: Ctx, rev_ids: list[str]) -> dict[str, list[dict]]:
    """Each revision's operations in order, each with its work center's name and today's hour rate, and its cost at
    that rate: by revision id, every id given (a revision with no operations has an empty list)."""
    x, wc = t.bom_operation_line, t.work_center
    found: dict[str, list[dict]] = {rev: [] for rev in rev_ids}
    if not rev_ids:
        return found
    rows = ctx.conn.execute(
        select(x.c.rev_id, x.c.sequence, x.c.operation, x.c.minutes, x.c.fixed_time, x.c.work_center_id,
               wc.c.name.label("work_center"), wc.c.hour_rate)
        .join(wc, (wc.c.company_id == x.c.company_id) & (wc.c.id == x.c.work_center_id))
        .where(x.c.company_id == ctx.company_id, x.c.rev_id.in_(rev_ids))
        .order_by(x.c.rev_id, x.c.sequence, x.c.line_no)).mappings()
    for r in rows:
        found[r["rev_id"]].append({
            "sequence": r["sequence"], "operation": r["operation"], "work_center": r["work_center"],
            "work_center_id": r["work_center_id"], "minutes": r["minutes"], "fixed_time": r["fixed_time"],
            "hour_rate": r["hour_rate"], "cost": operation_cost(r["hour_rate"], r["minutes"], ctx.currency)})
    return found
