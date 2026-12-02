"""The unpaid supplier bills count: how many supplier bills are still unpaid.

An unpaid bill is an open row of `supplier_payable` of any kind a bill can
be: a supplier bill, a delivery still owed or an opening supplier item
(`payables.item_sources()`), company-wide, dated on or before the period end.
The status and ordering meaning follow `_items` / `open_items`
(`payables.py`); the count shape follows `invoice_count_metric` (the sales
plugin).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from .common import Ctx
from .metrics import Metric, MetricResult
from .payable_tables import supplier_payable
from .payables import item_sources
from .periods import Period

BASIS = "open supplier bills, deliveries still owed and opening supplier items"


def run(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    t = supplier_payable
    q = (select(t.c.id, t.c.source_type, t.c.source_number).where(
        t.c.company_id == ctx.company_id, t.c.source_type.in_(item_sources()),
        t.c.status == "open", t.c.posting_date <= period.end)
         .order_by(t.c.posting_date, t.c.source_number, t.c.opening_sequence, t.c.id))
    rows = ctx.conn.execute(q).all()
    if not rows:
        return MetricResult("unpaid_bill_count", "Unpaid supplier bills", period, BASIS, None,
                            unit="count", as_of=True)
    bills: set[str] = set()
    others = 0
    for row in rows:
        if row.source_type == "supplier_bill" or row.source_number.startswith("BILL-"):
            # An item that names a bill counts with that bill: a taxed takeover
            # holds two open items under its bill number (the taken-over
            # delivery item and the tax item), and both count once.
            bills.add(row.source_number)
        else:
            others += 1
    count = len(bills) + others
    return MetricResult("unpaid_bill_count", "Unpaid supplier bills", period, BASIS,
                        Decimal(count), unit="count", row_count=count, as_of=True)


UNPAID_BILLS = Metric("unpaid_bill_count", "Unpaid supplier bills",
                      "how many supplier bills are still unpaid", run, as_of=True, planned=None)
