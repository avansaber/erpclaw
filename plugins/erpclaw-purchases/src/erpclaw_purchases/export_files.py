"""Purchases' export file: bills as CSV rows.

The builder returns its header and its rows as plain dicts; money crosses as the database's exact spelling
(SQL casts, like the journal CSV). It reads this plugin's bill and supplier credit tables and the core's party,
payable item and supplier payment tables, with SELECT only. A submitted bill owes, on the end date, the sum
over its payable items of each item's own amount less what stood against that item then. Its items are its
own item and the goods receipt item it took over, which keeps the receipt's source and carries the bill's
number.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import payables
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.export_rows import _money, _reversal_dates, _stood_at
from erpclaw_core.money import to_decimal
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation

from . import order_tables as ot
from . import tables as t

BILL_HEADER = ("number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status")

BILL_SOURCE = "supplier_bill"


def _bills(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    bill = t.purchase_bill
    wanted = ("number", "supplier_id", "bill_date", "due_date", "currency", "total", "status")
    missing = [name for name in wanted if name not in bill.c]
    if missing:
        raise Refusal(f"The purchases bill table has no column {missing[0]}; bills cannot be exported.",
                      "bill_columns_missing")
    party, open_item = m.party, supplier_payable
    rows = ctx.conn.execute(select(
        bill.c.id.label("bill_id"), bill.c.number, party.c.name.label("supplier"), bill.c.bill_date,
        bill.c.due_date, bill.c.currency,
        bill.c.total, bill.c.status, open_item.c.id.label("payable_id"),
        open_item.c.amount.label("payable_amount")).select_from(bill.join(
            party, (party.c.company_id == bill.c.company_id) & (party.c.id == bill.c.supplier_id)).outerjoin(
            open_item, (open_item.c.company_id == bill.c.company_id)
            & (open_item.c.source_type == BILL_SOURCE) & (open_item.c.source_id == bill.c.id))).where(
        bill.c.company_id == ctx.company_id, bill.c.bill_date >= lo, bill.c.bill_date <= hi
    ).order_by(bill.c.number)).mappings().all()
    # The goods receipt items the bills read took over, in a query of their own so that a taxed bill, with
    # its own item and a taken one, keeps one row: matched as list_bills matches them, by the receipt
    # source, the bill's number, its company and its supplier.
    taken: dict[str, list[dict]] = {}
    for item in ctx.conn.execute(select(
            bill.c.id.label("bill_id"), open_item.c.id, open_item.c.amount).select_from(bill.join(
            open_item, (open_item.c.company_id == bill.c.company_id)
            & (open_item.c.supplier_id == bill.c.supplier_id)
            & (open_item.c.source_type == payables.DELIVERY) & (open_item.c.source_number == bill.c.number))).where(
            bill.c.company_id == ctx.company_id, bill.c.bill_date >= lo, bill.c.bill_date <= hi
    ).order_by(open_item.c.id)).mappings():
        taken.setdefault(item["bill_id"], []).append({"id": item["id"], "amount": item["amount"]})
    alloc_rows = ctx.conn.execute(select(
        supplier_payment_allocation.c.payable_id, supplier_payment_allocation.c.amount,
        supplier_payment.c.posting_date, supplier_payment.c.id).select_from(
        supplier_payment_allocation.join(supplier_payment, (supplier_payment.c.company_id
                                                             == supplier_payment_allocation.c.company_id)
                                         & (supplier_payment.c.id
                                            == supplier_payment_allocation.c.payment_id))).where(
        supplier_payment_allocation.c.company_id == ctx.company_id)).mappings().all()
    pay_reversed = _reversal_dates(ctx, "supplier_payment")
    paid: dict[str, Decimal] = {}
    for alloc_row in alloc_rows:
        if alloc_row["posting_date"] <= hi and _stood_at(pay_reversed, alloc_row["id"], hi):
            key = alloc_row["payable_id"]
            paid[key] = paid.get(key, Decimal(0)) + to_decimal(alloc_row["amount"])
    credit = ot.supplier_credit
    credit_alloc = ot.supplier_credit_allocation
    credit_rows = ctx.conn.execute(select(
        credit_alloc.c.payable_id, credit_alloc.c.amount).select_from(
        credit_alloc.join(credit, (credit.c.company_id == credit_alloc.c.company_id)
                                  & (credit.c.id == credit_alloc.c.credit_id))).where(
        credit_alloc.c.company_id == ctx.company_id, credit.c.credit_date <= hi)).mappings().all()
    credited: dict[str, Decimal] = {}
    for alloc_row in credit_rows:
        key = alloc_row["payable_id"]
        credited[key] = credited.get(key, Decimal(0)) + to_decimal(alloc_row["amount"])
    bill_reversed = _reversal_dates(ctx, BILL_SOURCE)
    out = []
    for row in rows:
        row = dict(row)
        # A draft bill opens no payable, so it owes nothing yet. A cancelled bill owes nothing once its
        # reversal is dated on or before the end date; cancelled later, it still owes what it owed then.
        if row["status"] == "draft":
            owed = Decimal(0)
        elif row["bill_id"] in bill_reversed and bill_reversed[row["bill_id"]] <= hi:
            owed = Decimal(0)
        else:
            # Each of the bill's items counts at its own amount, less the payments and credits that stood
            # against it on the end date. A receipt paid in part before its bill keeps its full amount and
            # that payment, so the bill's total less its payments would be wrong. A bill with no item
            # found owes its total, as list_bills reads it.
            items = taken.get(row["bill_id"], [])
            if row["payable_id"] is not None:
                items = [{"id": row["payable_id"], "amount": row["payable_amount"]}, *items]
            if not items:
                owed = to_decimal(row["total"])
            else:
                owed = sum((to_decimal(item["amount"]) - paid.get(item["id"], Decimal(0))
                            - credited.get(item["id"], Decimal(0)) for item in items), Decimal(0))
        entry = {"number": row["number"], "supplier": row["supplier"], "bill_date": row["bill_date"],
                 "due_date": row["due_date"], "currency": row["currency"],
                 "total": _money(to_decimal(row["total"]), row["currency"]),
                 "outstanding": _money(owed, row["currency"]), "status": row["status"]}
        out.append(entry)
    return BILL_HEADER, out
