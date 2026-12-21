"""The number lookup of the purchases plugin's voucher types.

A supplier bill posts under its internal row id, never its BILL number, so
the books need both ways between the two: the number of a posting (for the
general ledger, the transaction list and the recategorize card) and the
posting of a number (so `resolve_posting` finds "BILL-2026-00001"). One read
service, `voucher_numbers`, answers both; the transactions and reports
plugins call it through the registry, never this module.

This replaces the general ledger's old bills lookup through the core's
payable mirror: the owning row's number is read here, where the bill lives.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import (
    VoucherNumber as VoucherNumber,
    VoucherNumbersIn,
    VoucherNumbersOut,
    VoucherPair as VoucherPair,
    VoucherPosting as VoucherPosting,
)

from . import order_tables as ot
from . import tables as t

VOUCHER_TYPE = "supplier_bill"
RECEIPT_TYPE = "purchase_receipt"


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked bill pair's BILL number and each asked purchase receipt
    pair's PRN number, and the one bill or receipt posting the asked number
    names. A pair of another type, or with no bill or receipt row, stays
    out; a number neither carries answers no posting."""
    numbers: list[dict] = []
    ids = list(dict.fromkeys(p.voucher_id for p in inp.pairs if p.voucher_type == VOUCHER_TYPE))
    if ids:
        found = {row.id: row.number for named in dialect.id_filters(ctx.conn, t.purchase_bill.c.id, ids)
                 for row in ctx.conn.execute(select(t.purchase_bill.c.id, t.purchase_bill.c.number).where(
                     t.purchase_bill.c.company_id == ctx.company_id, named))}
        for pair in inp.pairs:
            if pair.voucher_type == VOUCHER_TYPE and pair.voucher_id in found:
                numbers.append({"voucher_type": VOUCHER_TYPE, "voucher_id": pair.voucher_id,
                                "number": found[pair.voucher_id]})
    receipt_ids = list(dict.fromkeys(
        p.voucher_id for p in inp.pairs if p.voucher_type == RECEIPT_TYPE))
    if receipt_ids:
        r = ot.purchase_receipt
        receipts = {row.id: row.number for named in dialect.id_filters(ctx.conn, r.c.id, receipt_ids)
                    for row in ctx.conn.execute(select(r.c.id, r.c.number).where(
                        r.c.company_id == ctx.company_id, named))}
        for pair in inp.pairs:
            if pair.voucher_type == RECEIPT_TYPE and pair.voucher_id in receipts:
                numbers.append({"voucher_type": RECEIPT_TYPE, "voucher_id": pair.voucher_id,
                                "number": receipts[pair.voucher_id]})
    posting = None
    if inp.number is not None:
        row_id = ctx.conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.company_id == ctx.company_id,
            t.purchase_bill.c.number == inp.number)).scalar_one_or_none()
        if row_id is not None:
            posting = {"voucher_type": VOUCHER_TYPE, "voucher_id": row_id}
        else:
            receipt_id = ctx.conn.execute(select(ot.purchase_receipt.c.id).where(
                ot.purchase_receipt.c.company_id == ctx.company_id,
                ot.purchase_receipt.c.number == inp.number)).scalar_one_or_none()
            if receipt_id is not None:
                posting = {"voucher_type": RECEIPT_TYPE, "voucher_id": receipt_id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
