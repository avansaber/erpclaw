"""Customer credits: payments not yet used, per customer, on one date.

The figures are the credit rows of the sales open-invoices read on the date:
a row below zero in books money is credit the customer holds, shown here as
a positive figure. A row above zero is money owed back, not credit: the part
of a refund whose payment was undone since. It stays out, and the customer's
credit in books money covers it first, the oldest payment first, so that
credit is shown less what it covers. Every total adds books money only; a
foreign payment also names its credit in its own currency.
"""
from __future__ import annotations

import calendar
import datetime as dt
from decimal import Decimal

from erpclaw_core import masters
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.plugins import call_service

from erpclaw_reports import shared

REPORT_NAME = "customer_credits"
TITLE = "Customer credits: payments not yet used, per customer"

ZERO = Decimal("0")
SALES_OFF_TEXT = "Customer credits cannot be shown: the sales app is switched off."


def _own_figure(ctx: Ctx, row: dict) -> dict:
    """A payment in another currency: its credit in that currency, named beside the books figure."""
    currency = row["currency"]
    if currency == ctx.currency:
        return {}
    own = -to_decimal(row["outstanding"])
    return {"transaction_currency": currency,
            "transaction_credit": format(quantize(own, currency), "f"),
            "_own_shown": f"{fmt(own, currency)} {currency}"}


def build(ctx: Ctx, inp) -> Result:
    period = None
    if inp.period is not None:
        period = shared.resolve_period(ctx, inp)
    asked = inp.as_of
    capped_note = ""
    if asked is not None:
        as_of, capped = shared.resolve_as_of(ctx, inp)
        if capped:
            capped_note = f" (today; you asked for {asked:%d %b %Y})"
    elif period is not None:
        end = period.end
        if inp.period.kind == "this_month":
            end = dt.date(ctx.today.year, ctx.today.month,
                          calendar.monthrange(ctx.today.year, ctx.today.month)[1])
        if end > ctx.today:
            as_of = ctx.today
            capped_note = f" (today; the period ends {end:%d %b %Y})"
        else:
            as_of = end
    else:
        as_of = ctx.today

    customer_id = None
    customer_name = None
    if inp.customer is not None:
        cust = masters.find_customer(ctx, inp.customer)
        customer_id = cust["id"]
        customer_name = cust["name"]

    args: dict = {"as_of": as_of.isoformat()}
    if customer_id is not None:
        args["customer_id"] = customer_id
    try:
        out = call_service(ctx, "reports", "sales.open_invoices", args)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        data = {
            "report": REPORT_NAME,
            "as_of": as_of.isoformat(),
            "currency": ctx.currency,
            "customer": customer_name,
            "total": None,
            "rows": [],
            "subtotals": [],
        }
        return Result(SALES_OFF_TEXT, data)

    rows_in = sorted(out.get("credits", []), key=lambda r: (r["posting_date"], r["payment"]))
    owed: dict[str, Decimal] = {}
    for row in rows_in:
        functional = Decimal(row["functional_outstanding"])
        if functional > 0 and row["currency"] == ctx.currency:
            owed[row["customer_id"]] = owed.get(row["customer_id"], ZERO) + functional
    items: list[dict] = []
    for row in rows_in:
        functional = Decimal(row["functional_outstanding"])
        if functional >= 0:
            continue
        if row["currency"] == ctx.currency and owed.get(row["customer_id"], ZERO) > 0:
            covers = min(owed[row["customer_id"]], -functional)
            owed[row["customer_id"]] -= covers
            functional += covers
            if functional == 0:
                continue
        items.append(
            {
                "customer": row["customer"],
                "payment": row["payment"],
                "posting_date": dt.date.fromisoformat(row["posting_date"]),
                "credit": -functional,
                **_own_figure(ctx, row),
            }
        )
    items.sort(key=lambda it: (it["customer"], it["posting_date"], it["payment"]))

    total = sum((it["credit"] for it in items), ZERO)
    by_customer: dict[str, Decimal] = {}
    for it in items:
        by_customer[it["customer"]] = by_customer.get(it["customer"], ZERO) + it["credit"]
    subtotals = [
        {"customer": name, "total": format(by_customer[name], "f")}
        for name in sorted(by_customer)
    ]

    rows = []
    for it in items:
        row = {
            "customer": it["customer"],
            "payment": it["payment"],
            "posting_date": it["posting_date"].isoformat(),
            "credit": format(it["credit"], "f"),
        }
        if "transaction_currency" in it:
            row["transaction_currency"] = it["transaction_currency"]
            row["transaction_credit"] = it["transaction_credit"]
        rows.append(row)

    data = {
        "report": REPORT_NAME,
        "as_of": as_of.isoformat(),
        "currency": ctx.currency,
        "customer": customer_name,
        "total": format(total, "f"),
        "rows": rows,
        "subtotals": subtotals,
    }

    if not items:
        return Result(f"No customer holds credit at {as_of:%d %b %Y}.", data)

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "credit held")
    figures = [total_shown]
    customer_note = f" for {customer_name}" if customer_name is not None else ""
    count = len(items)
    head = (
        f"{total_shown} of credit held for customers at {as_of:%d %b %Y}"
        f"{capped_note}{customer_note}: {count} payment{'s' if count != 1 else ''}."
    )
    lines = [head]
    visible = items[:8]
    for it in visible:
        shown = sh.amount(it["credit"], "row", it["payment"])
        figures.append(shown)
        if "transaction_currency" in it:
            shown = f"{shown} ({it['_own_shown']})"
        lines.append(
            f"  {it['customer']}  {it['payment']} from {it['posting_date']:%d %b %Y}  {shown}"
        )
    tail_line = shared.tail(len(items), len(visible))
    if tail_line:
        lines.append(tail_line)
    return Result("\n".join(lines), data, figures, sh.amounts)
