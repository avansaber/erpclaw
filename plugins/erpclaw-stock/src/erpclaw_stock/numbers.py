"""The number lookup of the stock plugin's voucher types.

A stock movement posts under its internal voucher id, never its number, so
the books need both ways between the two: the number of a posting (for the
general ledger, the transaction list and the recategorize card) and the
posting of a number (so `resolve_posting` finds it). One read service,
`voucher_numbers`, answers both; the transactions and reports plugins call it
through the registry, never this module.

Only movements with a stock voucher row are answered: opening stock, counts,
write-offs, goods received and moves. A bare stock receipt carries its caller's
voucher id with no row of ours, so its pairs stay silent and its callers keep
the existing fallback.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t

# Each voucher kind, with the voucher type its posting carries.
KINDS = {"opening": "stock_opening", "count": "stock_count", "write_off": "stock_write_off",
         "goods_received": "stock_goods_received", "move": "stock_move"}
TYPES = {v: k for k, v in KINDS.items()}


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
    """Each asked movement pair's number, and the one movement posting the
    asked number names. A pair of another type, with no voucher row, or whose
    row is of another kind stays out; a number no voucher carries answers no
    posting."""
    numbers: list[dict] = []
    ours = [p for p in inp.pairs if p.voucher_type in TYPES]
    if ours:
        found = {(row.id, KINDS[row.kind]): row.number for row in ctx.conn.execute(
            select(t.voucher.c.id, t.voucher.c.kind, t.voucher.c.number).where(
                t.voucher.c.company_id == ctx.company_id,
                t.voucher.c.id.in_(list({p.voucher_id for p in ours})))).all()}
        for pair in ours:
            if (pair.voucher_id, pair.voucher_type) in found:
                numbers.append({"voucher_type": pair.voucher_type, "voucher_id": pair.voucher_id,
                                "number": found[(pair.voucher_id, pair.voucher_type)]})
    posting = None
    if inp.number is not None:
        row = ctx.conn.execute(select(t.voucher.c.id, t.voucher.c.kind).where(
            t.voucher.c.company_id == ctx.company_id, t.voucher.c.number == inp.number)
        ).first()
        if row is not None:
            posting = {"voucher_type": KINDS[row.kind], "voucher_id": row.id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
