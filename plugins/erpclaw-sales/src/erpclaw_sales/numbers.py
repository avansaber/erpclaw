"""The number lookup of the sales plugin's voucher types.

A sales document posts under its internal row id, never its number, so the
books need both ways between the two: the number of a posting (for the
general ledger, the transaction list and the recategorize card) and the
posting of a number (so `resolve_posting` finds "INV-2026-00001"). One read
service, `voucher_numbers`, answers both; the transactions and reports
plugins call it through the registry, never this module.

Only documents that carry a number are answered: invoices, payments,
deliveries, credit notes and refunds. Discounts and write-offs post under an
id with no number of their own, so their pairs stay silent and their callers
keep the existing fallback.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t

# Each numbered document, with the voucher type its posting carries.
TABLES = (
    ("sales_invoice", t.invoice),
    ("sales_payment", t.payment),
    ("sales_delivery", t.delivery),
    ("sales_credit_note", t.credit_note),
    ("sales_refund", t.refund),
)


class VoucherPair(ServiceModel):
    voucher_type: str
    voucher_id: str


class VoucherNumbersIn(ServiceModel):
    pairs: list[VoucherPair] = Field(default_factory=list)
    number: str | None = None


class VoucherNumber(ServiceModel):
    voucher_type: str
    voucher_id: str
    number: str


class VoucherPosting(ServiceModel):
    voucher_type: str
    voucher_id: str


class VoucherNumbersOut(ServiceModel):
    numbers: list[VoucherNumber] = Field(default_factory=list)
    posting: VoucherPosting | None = None


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked pair's document number, and the one posting the asked number
    names. A pair of another type, or with no row of ours, stays out; a number
    no numbered document carries answers no posting."""
    numbers: list[dict] = []
    if inp.pairs:
        wanted: dict[str, list[str]] = {}
        for pair in inp.pairs:
            wanted.setdefault(pair.voucher_type, []).append(pair.voucher_id)
        for voucher_type, table in TABLES:
            ids = list(dict.fromkeys(wanted.get(voucher_type, [])))
            if not ids:
                continue
            found = {row.id: row.number for row in ctx.conn.execute(
                select(table.c.id, table.c.number).where(
                    table.c.company_id == ctx.company_id, table.c.id.in_(ids))).all()}
            for vid in wanted[voucher_type]:
                if vid in found:
                    numbers.append({"voucher_type": voucher_type, "voucher_id": vid,
                                    "number": found[vid]})
    posting = None
    if inp.number is not None:
        for voucher_type, table in TABLES:
            row_id = ctx.conn.execute(select(table.c.id).where(
                table.c.company_id == ctx.company_id, table.c.number == inp.number)
            ).scalar_one_or_none()
            if row_id is not None:
                posting = {"voucher_type": voucher_type, "voucher_id": row_id}
                break
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
