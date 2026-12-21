"""What customers had paid on each invoice by a date, for profit and loss on a cash basis.

A payment is tied to invoices only when it is recorded, and an allocation has no date of its own: its date is
its payment's date. Each allocation carries its books amount at the invoice's own rate, and the allocation that
closes an invoice takes its whole books outstanding, so the books amounts of a fully paid invoice add up to its
books total. A payment counts on a day when it was received on or before it and no reversal dated on or before
it undid it: the same rule aged receivables reads.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import quantize, to_decimal

from . import tables as t
from .report_reads import _by, _of_payments, _payments

ZERO = Decimal("0")


class PaidOnInvoicesIn(ServiceModel):
    start: dt.date
    end: dt.date


class PaidOnInvoiceRow(ServiceModel):
    invoice_id: str  # the voucher id its posting carries
    invoice: str
    functional_total: str  # books money, as every figure here
    paid_before: str  # paid by the day before `start`
    paid_by_end: str  # paid by `end`
    opening: bool  # brought in from earlier books


class PaidOnInvoicesOut(ServiceModel):
    rows: list[PaidOnInvoiceRow]


def _paid_by(ctx: Ctx, day: dt.date) -> dict[str, Decimal]:
    """Per invoice, the books amount of the payments that stood on the day."""
    _, live = _payments(ctx, day, None)
    if not live:
        return {}
    a = t.allocation
    rows = [r for r in ctx.conn.execute(_of_payments(
        ctx, a, day, None, a.c.payment_id, a.c.invoice_id, a.c.functional_amount)).mappings()
        if r["payment_id"] in live]
    return {invoice_id: sums[0] for invoice_id, sums in _by(rows, "invoice_id", "functional_amount").items()}


def paid_on_invoices_fn(ctx: Ctx, inp: PaidOnInvoicesIn) -> dict:
    """One row for each invoice whose paid amount differs between the day before `start` and `end`."""
    before = _paid_by(ctx, inp.start - dt.timedelta(days=1))
    by_end = _paid_by(ctx, inp.end)
    changed = {iid for iid in set(before) | set(by_end) if before.get(iid, ZERO) != by_end.get(iid, ZERO)}
    if not changed:
        return {"rows": []}
    al = t.allocation
    last = max(inp.end, inp.start - dt.timedelta(days=1))  # a start after the end still finds them all
    paid_on = _of_payments(ctx, al, last, None, al.c.invoice_id)  # holds every changed invoice
    invoices = [row for row in ctx.conn.execute(select(
        t.invoice.c.id, t.invoice.c.number, t.invoice.c.functional_total, t.invoice.c.opening).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id.in_(paid_on)).order_by(
        t.invoice.c.number)).mappings() if row["id"] in changed]

    def money(value) -> str:
        return format(quantize(to_decimal(value), ctx.currency), "f")

    return {"rows": [{
        "invoice_id": row["id"], "invoice": row["number"],
        "functional_total": money(row["functional_total"]),
        "paid_before": money(before.get(row["id"], ZERO)),
        "paid_by_end": money(by_end.get(row["id"], ZERO)),
        "opening": bool(row["opening"])} for row in invoices]}


SERVICES = [Service("paid_on_invoices", "read", PaidOnInvoicesIn, PaidOnInvoicesOut, paid_on_invoices_fn)]
