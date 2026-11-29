"""The open sales invoices count: how many sales invoices are still open.

Company-wide: submitted invoices not fully paid. The count shape follows
`invoice_count_metric` (the sales plugin) and the unpaid supplier bills
count (core).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.metrics import Metric, MetricResult
from erpclaw_core.periods import Period

from . import tables as t

BASIS = "sales invoices still open"


def run(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    # the statuses of STATUS_SETS["open"]: submitted, not fully paid
    q = (select(t.invoice.c.id).where(t.invoice.c.company_id == ctx.company_id,
                                     t.invoice.c.status.in_(("submitted", "partly_paid")))
         .order_by(t.invoice.c.posting_date, t.invoice.c.number))
    rows = ctx.conn.execute(q).all()
    if not rows:
        return MetricResult("open_invoice_count", "Open invoices", period, BASIS, None,
                            unit="count", as_of=True)
    return MetricResult("open_invoice_count", "Open invoices", period, BASIS,
                        Decimal(len(rows)), unit="count", row_count=len(rows), as_of=True)


OPEN_INVOICE_COUNT = Metric("open_invoice_count", "Open invoices",
                            "how many sales invoices are still open", run,
                            as_of=True, planned=None)
