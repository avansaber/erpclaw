"""Spend per supplier in a period, ranked highest first, submitted bills only.

A bill counts on its own day. The cancel of a bill and a supplier credit count with a minus, each on its own day,
so a period that holds a bill and its cancel counts neither, and a cancel in a later period lowers that period
and leaves the bill's period as it was. An opening bill (brought in from earlier books) is no spend of the period: its posting has a line on the account of
role `opening_clearing`, which a recorded bill never posts to, and it is left out."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown

from erpclaw_reports import shared

REPORT_NAME = "purchases_by_vendor"
TITLE = "Purchases by vendor"

ZERO = Decimal("0")

SUPPLIER_BILL = "supplier_bill"
# The kinds of posting that move spend: a bill adds, the cancel of a bill and a supplier credit take off.
SPEND_TYPES = (SUPPLIER_BILL, SUPPLIER_BILL + ":reversal", "supplier_credit")
OPENING_ROLE = "opening_clearing"


def _when(period) -> str:
    start, end = period.start, period.end
    if start.year == end.year and (start.month, start.day) == (1, 1) and (end.month, end.day) == (12, 31):
        return f"in {start.year}"
    return f"for {start:%d %b %Y} to {end:%d %b %Y}"


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    only = masters.find_supplier(ctx, inp.supplier) if inp.supplier is not None else None

    le, p = m.ledger_entry, m.posting
    opening_line, opening_account = m.ledger_entry.alias("opening_line"), m.account.alias("opening_account")
    opening = (select(opening_line.c.posting_id)
               .join(opening_account, opening_account.c.id == opening_line.c.account_id)
               .where(opening_line.c.company_id == ctx.company_id,
                      opening_account.c.company_id == ctx.company_id,
                      opening_account.c.account_type == OPENING_ROLE))
    bills = (select(le.c.party_id.label("supplier_id"), le.c.functional_credit.label("credit"),
                    le.c.functional_debit.label("debit"), m.party.c.name)
             .join(p, p.c.id == le.c.posting_id)
             .join(m.account, m.account.c.id == le.c.account_id)
             .join(m.party, m.party.c.id == le.c.party_id)
             .where(le.c.company_id == ctx.company_id,
                    p.c.company_id == ctx.company_id,
                    m.account.c.company_id == ctx.company_id,
                    m.party.c.company_id == ctx.company_id,
                    m.account.c.account_type == "payable",
                    p.c.voucher_type.in_(SPEND_TYPES),
                    p.c.id.not_in(opening),
                    p.c.posting_date >= period.start,
                    p.c.posting_date <= period.end))
    if only is not None:
        bills = bills.where(le.c.party_id == only["id"])

    names: dict[str, str] = {}
    billed: dict[str, Decimal] = {}
    for row in ctx.conn.execute(bills).all():
        names[row.supplier_id] = row.name
        billed[row.supplier_id] = (billed.get(row.supplier_id, ZERO)
                                   + Decimal(row.credit or 0) - Decimal(row.debit or 0))

    ranked = sorted(
        ((names[sid], billed[sid]) for sid in names if billed.get(sid, ZERO) != 0),
        key=lambda r: (-r[1], r[0]))

    rows = [{"supplier": name, "billed": format(total, "f")} for name, total in ranked]
    total = sum((subtotal for _, subtotal in ranked), ZERO)
    data = {"report": REPORT_NAME, "total": format(total, "f"), "currency": ctx.currency,
            "from": period.start.isoformat(), "to": period.end.isoformat(), "rows": rows}
    if not rows:
        return Result(shared.zero_text(), data)

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "spend")
    best_shown = sh.amount(Decimal(rows[0]["billed"]), "row", rows[0]["supplier"])
    figures = [total_shown, best_shown]
    count = len(rows)
    lines = [f"{total_shown} spend {_when(period)} with {count} "
             f"supplier{'s' if count != 1 else ''}; biggest is {rows[0]['supplier']} at {best_shown}."]
    visible = rows[:8]
    for row in visible:
        row_shown = sh.amount(Decimal(row["billed"]), "row", row["supplier"])
        figures.append(row_shown)
        lines.append(f"  {row['supplier']}  {row_shown}")
    tail_line = shared.tail(len(rows), len(visible))
    if tail_line:
        lines.append(tail_line)
    return Result("\n".join(lines), data, figures, sh.amounts)
