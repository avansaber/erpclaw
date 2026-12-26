"""Sales tax report: per tax for a period, sales, tax collected, tax on bills,
paid to the office, other entries and owed, with what was owed before and at the end.

Every tax figure comes from one call of `owed_by_tax` in this package. The owed at
the end is the balance of the tax account; owed before, the period's owed and
the end add up. No tax figure is worked out here and no tax row or ledger
line is read. The basis is accrual, as the shared math is. One more line, the
sales that no tax row holds, comes from `sales_without_tax` in the same module, and the purchases that none
holds from `purchases_without_tax`.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import quantize
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of, period_for

from .report import owed_by_tax, purchases_without_tax, sales_without_tax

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
    before the period and at its end (the balance of the tax account), the
    entries that no tax document made, and the check lines for foreign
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
    total = sum((p.owed for p in per), zero)
    total_end = sum((p.at_end for p in per), zero)
    sh = Shown(ctx.currency)
    figures: list[str] = []
    # What is owed at the end comes first, then how far it moved in the period: the two figures stand in the
    # list of amounts in the order of the text.
    head_end = sh.amount(total_end, "total", "owed at the end")
    figures.append(head_end)
    if total >= 0:
        head_total = sh.amount(total, "total", "owed for the period")
        moved = f"{head_total} more than at the start of the period"
    else:
        # the figure has no sign in the text, so none in the list of amounts; the data keeps the signed total
        head_total = sh.amount(-total, "total", "less than at the start of the period")
        moved = f"{head_total} less than at the start of the period"
    figures.append(head_total)
    lines = [f"Sales tax {period.phrase}, {period.start:%d %b %Y} to {period.end:%d %b %Y}, "
             f"accrual: {head_end} owed at {period.end:%d %b %Y}, {moved}."]
    rows = []
    for p in per:
        shown = []
        for value, column in ((p.base, "base"), (p.collected, "collected"),
                              (p.on_bills, "on_bills"), (p.to_office, "paid")):
            figure = sh.amount(value, "row", f"{p.name} {column}")
            figures.append(figure)
            shown.append(figure)
        other_text = ""
        if p.other != zero:
            figure = sh.amount(p.other, "row", f"{p.name} other")
            figures.append(figure)
            other_text = f", other entries {figure}"
        # the amounts are added in the order the text reads them
        tail = []
        for value, column in ((p.owed, "owed"), (p.before, "owed_before")):
            figure = sh.amount(value, "row", f"{p.name} {column}")
            figures.append(figure)
            tail.append(figure)
        from_move = ""
        if p.before_move != zero:
            figure = sh.amount(p.before_move, "row", f"{p.name} before the move")
            figures.append(figure)
            from_move = f" ({figure} of it from before the move)"
        figure = sh.amount(p.at_end, "row", f"{p.name} owed_at_end")
        figures.append(figure)
        tail.append(figure)
        lines.append(f"  {p.name}: sales {shown[0]}, tax collected {shown[1]}, "
                     f"on bills {shown[2]}, paid to the office {shown[3]}{other_text}, owed {tail[0]}; "
                     f"owed before {tail[1]}{from_move}, owed at the end {tail[2]}.")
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
                     "other": _money(p.other, ctx.currency),
                     "owed": _money(p.owed, ctx.currency),
                     "owed_before": _money(p.before, ctx.currency),
                     "before_move": _money(p.before_move, ctx.currency),
                     "owed_at_end": _money(p.at_end, ctx.currency),
                     "checks": checks})
    # the sales and purchases that no tax row holds: with the base of the taxed lines they make all of them before tax
    without = sales_without_tax(ctx, period.start, period.end)
    bought = purchases_without_tax(ctx, period.start, period.end)
    if without is not None:
        figure = sh.amount(without, "row", "sales without a tax")
        figures.append(figure)
        lines.append(f"Sales without a tax: {figure}." + (
            " Purchases without a tax are not in this report." if bought is None else ""))
        lines.append("Not in it: income typed in without an invoice, and the sale of an asset.")
    if bought is not None:
        figure = sh.amount(bought, "row", "purchases without a tax")
        figures.append(figure)
        lines.append(f"Purchases without a tax: {figure}. Not in it: goods received without a bill, and costs "
                     "booked from a bank line.")
    data = {**data_head, "rows": rows, "total": _money(total, ctx.currency),
            "total_at_end": _money(total_end, ctx.currency),
            "sales_without_tax": None if without is None else _money(without, ctx.currency),
            "purchases_without_tax": None if bought is None else _money(bought, ctx.currency)}
    return Result("\n".join(lines), data, figures, sh.amounts)


REPORT = Report("sales_tax",
                "Sales tax: collected, on bills, paid to the office, other entries and owed, per tax",
                build)
