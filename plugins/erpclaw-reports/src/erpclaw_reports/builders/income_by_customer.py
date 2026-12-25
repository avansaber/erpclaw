"""Income per customer in a period, ranked highest first, read from the income lines of the ledger.

Each posting's income lines go to the customer on its receivable line; the lines of a posting without one go
to "No customer". The sum is the income of the profit and loss on the accrual basis, without sales tax.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, select

from erpclaw_core import dialect, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.ledger import CLOSING

from erpclaw_reports import shared

REPORT_NAME = "income_by_customer"
TITLE = "Income by customer"

ZERO = Decimal("0")
NO_CUSTOMER = "No customer"
# Income lines of these postings lower what was invoiced: they are shown as credit notes.
CREDIT_TYPES = ("sales_credit_note", "sales_credit_note:reversal", "sales_discount", "sales_discount:reversal")


def _when(period) -> str:
    start, end = period.start, period.end
    if start.year == end.year and (start.month, start.day) == (1, 1) and (end.month, end.day) == (12, 31):
        return f"in {start.year}"
    return f"for {start:%d %b %Y} to {end:%d %b %Y}"


def _income_by_posting(ctx: Ctx, start, end) -> dict:
    """Books debit and credit on the income accounts of each posting in the period: posting id to
    (voucher type, debit, credit)."""
    ids = [a["id"] for a in shared.load_accounts(ctx, ["income"])]
    if not ids:
        return {}
    le, p = m.ledger_entry, m.posting
    q = (select(le.c.posting_id, p.c.voucher_type)
         .join(p, and_(p.c.id == le.c.posting_id, p.c.company_id == le.c.company_id))
         .where(le.c.company_id == ctx.company_id,
                le.c.account_id.in_(shared.with_merged(ids, shared.merge_targets(ctx))),
                p.c.posting_date.between(start, end), p.c.voucher_type != CLOSING))
    q = dialect.summed(ctx, q, (le.c.posting_id, p.c.voucher_type), (le.c.functional_debit, le.c.functional_credit))
    out: dict[str, list] = {}
    for posting_id, voucher_type, debit, credit in ctx.conn.execute(q):
        row = out.setdefault(posting_id, [voucher_type, ZERO, ZERO])
        row[1] += Decimal(debit)
        row[2] += Decimal(credit)
    return {k: tuple(v) for k, v in out.items()}


def _customer_of_posting(ctx: Ctx, posting_ids, start, end) -> dict:
    """Posting id to the party on its first receivable line."""
    le, a, p = m.ledger_entry, m.account, m.posting
    wanted = set(posting_ids)
    q = (select(le.c.posting_id, le.c.party_id)
         .join(a, and_(a.c.id == le.c.account_id, a.c.company_id == le.c.company_id))
         .join(p, and_(p.c.id == le.c.posting_id, p.c.company_id == le.c.company_id))
         .where(le.c.company_id == ctx.company_id, a.c.account_type == "receivable", le.c.party_id.is_not(None),
                p.c.posting_date.between(start, end))
         .order_by(le.c.posting_id, le.c.line_no))
    out: dict[str, str] = {}
    for posting_id, party_id in ctx.conn.execute(q):
        if posting_id in wanted and posting_id not in out:
            out[posting_id] = party_id
    return out


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    only = masters.find_customer(ctx, inp.customer) if inp.customer is not None else None

    by_posting = _income_by_posting(ctx, period.start, period.end)
    owner = _customer_of_posting(ctx, by_posting, period.start, period.end)
    invoiced: dict[str | None, Decimal] = {}
    credited: dict[str | None, Decimal] = {}
    for posting_id, (voucher_type, debit, credit) in by_posting.items():
        key = owner.get(posting_id)
        if only is not None and key != only["id"]:
            continue
        if voucher_type in CREDIT_TYPES:
            credited[key] = credited.get(key, ZERO) + debit - credit
        else:
            invoiced[key] = invoiced.get(key, ZERO) + credit - debit
    keys = [k for k in {*invoiced, *credited}
            if invoiced.get(k, ZERO) != 0 or credited.get(k, ZERO) != 0]
    names: dict[str | None, str] = {}
    named = [k for k in keys if k is not None]
    if named:
        names = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id.in_(named))).all())

    def row_of(key) -> tuple[str, Decimal, Decimal]:
        return (NO_CUSTOMER if key is None else names[key], invoiced.get(key, ZERO), credited.get(key, ZERO))

    ranked = sorted((row_of(k) for k in keys if k is not None), key=lambda r: (-(r[1] - r[2]), r[0]))
    # "No customer" stands last, whatever its size, and only when it is not zero.
    left = [r for r in (row_of(k) for k in keys if k is None) if r[1] - r[2] != 0]

    def as_data(name, inv_total, cn_total) -> dict:
        return {"customer": name, "invoiced": format(inv_total, "f"),
                "credit_notes": format(cn_total, "f"), "net": format(inv_total - cn_total, "f")}

    rows = [as_data(*r) for r in ranked]
    total = sum((inv_total - cn_total for _, inv_total, cn_total in ranked + left), ZERO)
    data = {"report": REPORT_NAME, "total": format(total, "f"), "currency": ctx.currency,
            "from": period.start.isoformat(), "to": period.end.isoformat(), "rows": rows}
    if left:
        data["no_customer"] = as_data(*left[0])
    if not rows and not left:
        return Result(shared.zero_text(), data)

    sh = Shown(ctx.currency)
    total_shown = sh.amount(total, "total", "income")
    figures = [total_shown]
    count = len(rows)
    if rows:
        best_shown = sh.amount(Decimal(rows[0]["net"]), "row", rows[0]["customer"])
        figures.append(best_shown)
        head = (f"{total_shown} income {_when(period)} from {count} customer{'s' if count != 1 else ''}, "
                f"without sales tax; best is {rows[0]['customer']} at {best_shown}.")
    else:
        head = f"{total_shown} income {_when(period)} from no customer, without sales tax."
    lines = [head]
    visible = rows[:8]
    for row in visible:
        net_shown = sh.amount(Decimal(row["net"]), "row", row["customer"])
        figures.append(net_shown)
        lines.append(f"  {row['customer']}  {net_shown}")
    tail_line = shared.tail(len(rows), len(visible))
    if tail_line:
        lines.append(tail_line)
    if left:
        net = left[0][1] - left[0][2]
        net_shown = sh.amount(net, "row", NO_CUSTOMER)
        figures.append(net_shown)
        lines.append(f"  {NO_CUSTOMER}  {net_shown}")
    return Result("\n".join(lines), data, figures, sh.amounts)
