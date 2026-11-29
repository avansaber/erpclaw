"""Income per customer in a period, ranked highest first, credit notes netted."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import masters
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.plugins import call_service

from erpclaw_reports import shared

REPORT_NAME = "income_by_customer"
TITLE = "Income by customer"

ZERO = Decimal("0")
SALES_OFF_NOTE = "Sales figures are not included: the sales plugin is switched off."


def _when(period) -> str:
    start, end = period.start, period.end
    if start.year == end.year and (start.month, start.day) == (1, 1) and (end.month, end.day) == (12, 31):
        return f"in {start.year}"
    return f"for {start:%d %b %Y} to {end:%d %b %Y}"


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    only = masters.find_customer(ctx, inp.customer) if inp.customer is not None else None

    args: dict = {"start": period.start.isoformat(), "end": period.end.isoformat()}
    if only is not None:
        args["customer_id"] = only["id"]
    try:
        out = call_service(ctx, "reports", "sales.income_by_customer", args)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        sales_off = True
        out = {"rows": []}
    else:
        sales_off = False

    ranked = sorted(
        (
            (r["customer"], Decimal(r["invoiced"]), Decimal(r["credit_notes"]))
            for r in out["rows"]
            if Decimal(r["invoiced"]) != 0 or Decimal(r["credit_notes"]) != 0
        ),
        key=lambda r: (-(r[1] - r[2]), r[0]))

    rows = [{"customer": name, "invoiced": format(inv_total, "f"),
             "credit_notes": format(cn_total, "f"), "net": format(inv_total - cn_total, "f")}
            for name, inv_total, cn_total in ranked]
    total = sum((inv_total - cn_total for _, inv_total, cn_total in ranked), ZERO)
    data = {"report": REPORT_NAME, "total": format(total, "f"), "currency": ctx.currency,
            "from": period.start.isoformat(), "to": period.end.isoformat(), "rows": rows}
    if not rows:
        text = shared.zero_text()
        if sales_off:
            text = f"{text}\n{SALES_OFF_NOTE}"
        return Result(text, data)

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "income")
    best_shown = sh.amount(Decimal(rows[0]["net"]), "row", rows[0]["customer"])
    figures = [total_shown, best_shown]
    count = len(rows)
    lines = [f"{total_shown} income {_when(period)} from {count} "
             f"customer{'s' if count != 1 else ''}; best is {rows[0]['customer']} at {best_shown}."]
    visible = rows[:8]
    for row in visible:
        net_shown = sh.amount(Decimal(row["net"]), "row", row["customer"])
        figures.append(net_shown)
        lines.append(f"  {row['customer']}  {net_shown}")
    tail_line = shared.tail(len(rows), len(visible))
    if tail_line:
        lines.append(tail_line)
    return Result("\n".join(lines), data, figures, sh.amounts)
