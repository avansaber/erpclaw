"""One small read of the purchases app for the tax report: what each bill and supplier's credit came to."""
from __future__ import annotations

from datetime import date
from typing import Literal

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import to_decimal

from . import order_tables as ot
from . import tables as t


class BillTotalsIn(ServiceModel):
    until: date | None = None  # the last day that counts; none: every day


class BillTotalRow(ServiceModel):
    voucher_type: Literal["supplier_bill", "supplier_credit"]
    voucher_id: str
    posting_date: str  # ISO day
    currency: str
    total: str  # in the document's own money, as it shows; a credit's too, positive
    status: str  # a bill's status; a credit has none that matters, so "submitted"


class BillTotalsOut(ServiceModel):
    rows: list[BillTotalRow]


def bill_totals_fn(ctx: Ctx, inp: BillTotalsIn) -> dict:
    """What each bill that is not a draft and each supplier's credit came to, in its own money. An opening bill
    is an old balance, not a purchase of these books: it is left out, and so is a credit against one. The caller
    counts a document only when it has a posting, or when it is a bill that took over the payable of goods
    received (it posts nothing of its own) and was not cancelled."""
    bill, credit = t.purchase_bill.c, ot.supplier_credit.c
    until_bill = [bill.bill_date <= inp.until] if inp.until is not None else []
    until_credit = [credit.credit_date <= inp.until] if inp.until is not None else []
    rows = [{"voucher_type": "supplier_bill", "voucher_id": r.id, "posting_date": r.bill_date.isoformat(),
             "currency": r.currency, "total": format(to_decimal(r.total), "f"), "status": r.status}
            for r in ctx.conn.execute(select(bill.id, bill.bill_date, bill.currency, bill.total, bill.status).where(
                bill.company_id == ctx.company_id, bill.status != "draft", bill.opening.is_(False), *until_bill))]
    opening = select(bill.id).where(bill.company_id == ctx.company_id, bill.opening.is_(True))
    rows += [{"voucher_type": "supplier_credit", "voucher_id": r.id, "posting_date": r.credit_date.isoformat(),
              "currency": r.currency, "total": format(to_decimal(r.total), "f"), "status": "submitted"}
             for r in ctx.conn.execute(select(credit.id, credit.credit_date, credit.currency, credit.total).where(
                 credit.company_id == ctx.company_id, credit.bill_id.not_in(opening), *until_credit))]
    return {"rows": rows}


BILL_TOTALS = Service("bill_totals", "read", BillTotalsIn, BillTotalsOut, bill_totals_fn)
SERVICES = [BILL_TOTALS]
