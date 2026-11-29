"""The number lookup of the expenses plugin's voucher types.

An expense posts under its internal row id, never its EXP number, so the
books need both ways between the two: the number of a posting (for the
general ledger, the transaction list and the recategorize card) and the
posting of a number (so `resolve_posting` finds "EXP-2026-00001"). One read
service, `voucher_numbers`, answers both; the transactions and reports
plugins call it through the registry, never this module.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t

VOUCHER_TYPE = "supplier_expense"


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
    """Each asked expense pair's EXP number, and the one expense posting the
    asked number names. A pair of another type, or with no expense row, stays
    out; a number no expense carries answers no posting."""
    numbers: list[dict] = []
    ids = list(dict.fromkeys(p.voucher_id for p in inp.pairs if p.voucher_type == VOUCHER_TYPE))
    if ids:
        found = {row.id: row.number for row in ctx.conn.execute(
            select(t.expense.c.id, t.expense.c.number).where(
                t.expense.c.company_id == ctx.company_id, t.expense.c.id.in_(ids))).all()}
        for pair in inp.pairs:
            if pair.voucher_type == VOUCHER_TYPE and pair.voucher_id in found:
                numbers.append({"voucher_type": VOUCHER_TYPE, "voucher_id": pair.voucher_id,
                                "number": found[pair.voucher_id]})
    posting = None
    if inp.number is not None:
        row_id = ctx.conn.execute(select(t.expense.c.id).where(
            t.expense.c.company_id == ctx.company_id, t.expense.c.number == inp.number)
        ).scalar_one_or_none()
        if row_id is not None:
            posting = {"voucher_type": VOUCHER_TYPE, "voucher_id": row_id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
