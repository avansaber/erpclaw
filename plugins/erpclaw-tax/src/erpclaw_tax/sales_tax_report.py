"""Sales tax report: per tax for a period, sales, tax collected, tax on bills,
paid to the office and owed, with what was owed before and at the end.

Every figure comes from `owed_by_tax` in this package: one call for the
period, one to its start (the day before) for owed before, and one to its end
for owed at the end. No tax figure is worked out here and no tax row or ledger
line is read. The basis is accrual, as the shared math is.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import quantize
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of, period_for

from .report import owed_by_tax

FILTERS = ("customer", "supplier", "party", "account", "order", "requester",
           "old_days", "root_type")


def _money(value: Decimal, currency: str) -> str:
    return format(quantize(value, currency), "f")


def _period(ctx: Ctx, inp) -> Period:
    """The period asked for, or this financial year to today when none is sent,
    as `get_metric` resolves a figure of a period."""
    co = ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()
    asked = getattr(inp, "period", None)
    if asked is None:
        start, _ = fiscal_year_bounds(fiscal_year_of(ctx.today, co), co)
        return Period(start, ctx.today, "this year")
    try:
        return period_for(asked.kind, ctx.today, co, year=asked.year,
                          start=asked.start, end=asked.end)
    except Refusal as exc:
        if exc.code == "bad_period":
            raise Refusal(exc.message, "invalid_period") from None
        raise


def build(ctx: Ctx, inp) -> Result:
    """One row per tax for the period, in name order, with the owed balance
    before the period and at its end, and the check lines for foreign
    vouchers whose rows and posting differ."""
    if getattr(inp, "as_of", None) is not None:
        raise Refusal("The sales tax report covers a period: send a period, not a date.",
                      "report_date_unsupported", field="as_of")
    for field in FILTERS:
        if getattr(inp, field, None) is not None:
            raise Refusal(f"The sales tax report covers the whole books: it takes no {field}.",
                          "report_filter_unsupported", field=field)
    period = _period(ctx, inp)
    per = owed_by_tax(ctx, period.start, period.end)
    data_head = {"report": "sales_tax", "from": period.start.isoformat(),
                 "to": period.end.isoformat(), "basis": "accrual",
                 "currency": ctx.currency}
    if not per:
        return Result("No sales tax is set up in these books.",
                      {**data_head, "rows": [], "total": None, "total_at_end": None},
                      [], [])
    zero = quantize(Decimal(0), ctx.currency)
    try:
        before_day = period.start - dt.timedelta(days=1)
    except OverflowError:
        before = {}
    else:
        before = {p.name: p.owed for p in owed_by_tax(ctx, None, before_day)}
    at_end = {p.name: p.owed for p in owed_by_tax(ctx, None, period.end)}
    total = sum((p.owed for p in per), zero)
    total_end = sum((at_end.get(p.name, zero) for p in per), zero)
    sh = Shown(ctx.currency)
    figures: list[str] = []
    head_total = sh.amount(total, "total", "owed for the period")
    figures.append(head_total)
    head_end = sh.amount(total_end, "total", "owed at the end")
    figures.append(head_end)
    lines = [f"Sales tax {period.phrase}, {period.start:%d %b %Y} to {period.end:%d %b %Y}, "
             f"accrual: {head_total} owed for the period; "
             f"{head_end} owed at {period.end:%d %b %Y}."]
    rows = []
    for p in per:
        owed_before = before.get(p.name, zero)
        owed_end = at_end.get(p.name, zero)
        shown = []
        for value, column in ((p.base, "base"), (p.collected, "collected"),
                              (p.on_bills, "on_bills"), (p.to_office, "paid"),
                              (p.owed, "owed"), (owed_before, "owed_before"),
                              (owed_end, "owed_at_end")):
            figure = sh.amount(value, "row", f"{p.name} {column}")
            figures.append(figure)
            shown.append(figure)
        lines.append(f"  {p.name}: sales {shown[0]}, tax collected {shown[1]}, "
                     f"on bills {shown[2]}, paid to the office {shown[3]}, owed {shown[4]}; "
                     f"owed before {shown[5]}, owed at the end {shown[6]}.")
        checks = []
        for check in p.checks:
            rows_figure = sh.amount(check.rows, "row", f"{p.name} rows")
            figures.append(rows_figure)
            ledger_figure = sh.amount(check.ledger, "row", f"{p.name} ledger")
            figures.append(ledger_figure)
            lines.append(f"  check {check.number}: its tax rows give {rows_figure}, "
                         f"its posting holds {ledger_figure}")
            checks.append({"number": check.number,
                           "rows": _money(check.rows, ctx.currency),
                           "ledger": _money(check.ledger, ctx.currency)})
        rows.append({"tax": p.name, "base": _money(p.base, ctx.currency),
                     "collected": _money(p.collected, ctx.currency),
                     "on_bills": _money(p.on_bills, ctx.currency),
                     "paid": _money(p.to_office, ctx.currency),
                     "owed": _money(p.owed, ctx.currency),
                     "owed_before": _money(owed_before, ctx.currency),
                     "owed_at_end": _money(owed_end, ctx.currency),
                     "checks": checks})
    data = {**data_head, "rows": rows, "total": _money(total, ctx.currency),
            "total_at_end": _money(total_end, ctx.currency)}
    return Result("\n".join(lines), data, figures, sh.amounts)


REPORT = Report("sales_tax",
                "Sales tax: collected, on bills, paid to the office and owed, per tax",
                build)
