"""The due day of the bill that took a delivery over.

A bill that names a delivery takes over its payable item: only the number of the item moves from the delivery's
to the bill's, so the item itself carries no due day. The read service `bill_due_dates` answers, for the numbers
asked, the due day of the bill that holds each number. The aged payables report asks it for the deliveries that a
bill has taken over, so they age from the bill's due day and not from the day of the delivery. Reads only; no
bill is changed.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from .tables import purchase_bill

NAME = "bill_due_dates"


class BillDueDatesIn(ServiceModel):
    numbers: list[str]


class BillDueDate(ServiceModel):
    number: str
    supplier_id: str
    due_date: dt.date


class BillDueDatesOut(ServiceModel):
    bills: list[BillDueDate]


def bill_due_dates(ctx: Ctx, inp: BillDueDatesIn) -> dict:
    """Each asked number that is a bill's number, with the bill's supplier and due day. A number that no bill
    holds is left out."""
    asked = list(dict.fromkeys(inp.numbers))
    found = []
    if asked:
        b = purchase_bill
        for named in dialect.id_filters(ctx.conn, b.c.number, asked):
            found += [{"number": row.number, "supplier_id": row.supplier_id, "due_date": row.due_date.isoformat()}
                      for row in ctx.conn.execute(select(b.c.number, b.c.supplier_id, b.c.due_date).where(
                          b.c.company_id == ctx.company_id, named))]
    found.sort(key=lambda row: row["number"])
    return {"bills": found}


SERVICES = [Service(NAME, "read", BillDueDatesIn, BillDueDatesOut, bill_due_dates)]
