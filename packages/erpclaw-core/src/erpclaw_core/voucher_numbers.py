"""The number lookup of the core's own voucher types.

A supplier payment posts under its internal row id, never its SPAY number, so
the books need both ways between the two: the number of a posting (for the
general ledger and the transaction list) and the posting of a number (so
`resolve_posting` finds "SPAY-2026-00001"). The opening position posts under
an internal id too, with its OP number in the posting's memo, so it needs the
same two ways, read from the posting row itself: no new column.

The core is not a plugin and has no `voucher_numbers` service: the
transactions plugin (`resolve_posting`, `list_transactions`) and the general
ledger call these two functions beside the plugins' services. Every read is
the company's own rows only; a missing row stays out, never a failure.

The five models below are the shape of every plugin's `voucher_numbers`
service, held once: the pairs and the number asked, and the numbers and the
posting answered.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from . import dialect
from . import models as m
from .common import Ctx
from .contracts import ServiceModel
from .payable_tables import supplier_payment

SUPPLIER_PAYMENT = "supplier_payment"
OPENING = "opening"

VOUCHER_TYPES = frozenset({SUPPLIER_PAYMENT, OPENING})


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


def numbers_for_pairs(ctx: Ctx, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Each asked core (voucher type, id) pair's document number: a supplier
    payment's SPAY number from its owning row, the opening position's OP
    number from its posting's memo. A pair of another type, or with no row,
    stays out, and the caller keeps its fallback."""
    out: dict[tuple[str, str], str] = {}
    if not pairs:
        return out
    pay_ids = list(dict.fromkeys(i for t, i in pairs if t == SUPPLIER_PAYMENT))
    if pay_ids:
        found = {row.id: row.number for named in dialect.id_filters(ctx.conn, supplier_payment.c.id, pay_ids)
                 for row in ctx.conn.execute(select(supplier_payment.c.id, supplier_payment.c.number).where(
                     supplier_payment.c.company_id == ctx.company_id, named))}
        for voucher_type, voucher_id in pairs:
            if voucher_type == SUPPLIER_PAYMENT and voucher_id in found:
                out[(voucher_type, voucher_id)] = found[voucher_id]
    open_ids = list(dict.fromkeys(i for t, i in pairs if t == OPENING))
    if open_ids:
        memos = {row.voucher_id: row.memo for named in dialect.id_filters(ctx.conn, m.posting.c.voucher_id, open_ids)
                 for row in ctx.conn.execute(select(m.posting.c.voucher_id, m.posting.c.memo).where(
                     m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == OPENING, named))}
        for voucher_type, voucher_id in pairs:
            if voucher_type == OPENING and memos.get(voucher_id):
                out[(voucher_type, voucher_id)] = memos[voucher_id]
    return out


def posting_for_number(ctx: Ctx, number: str) -> dict | None:
    """The one core posting a document number names: the supplier payment
    whose row carries the SPAY number, else the opening posting whose memo
    carries the OP number. A number no core row carries answers no posting."""
    row_id = ctx.conn.execute(select(supplier_payment.c.id).where(
        supplier_payment.c.company_id == ctx.company_id,
        supplier_payment.c.number == number)).scalar_one_or_none()
    if row_id is not None:
        return {"voucher_type": SUPPLIER_PAYMENT, "voucher_id": row_id}
    voucher_id = ctx.conn.execute(select(m.posting.c.voucher_id).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.voucher_type == OPENING,
        m.posting.c.memo == number)).scalar_one_or_none()
    if voucher_id is not None:
        return {"voucher_type": OPENING, "voucher_id": voucher_id}
    return None
