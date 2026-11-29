"""The number lookup of the tax plugin's voucher types.

A tax payment posts under its number itself: the voucher id IS the TPAY (or
TREF) number, so the number-of-a-posting direction has nothing to add and
stays silent (its callers keep the existing fallback). The
posting-of-a-number direction names the tax payment posting such a number was
posted with. One read service, `voucher_numbers`, answers; the transactions
and reports plugins call it through the registry, never this module.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

VOUCHER_TYPE = "tax_payment"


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
    """No pair is ever answered: a tax payment posting already carries its
    number. A number answers the tax payment posting when one was posted with
    it, else no posting."""
    posting = None
    if inp.number is not None:
        hit = ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER_TYPE,
            m.posting.c.voucher_id == inp.number)).first()
        if hit is not None:
            posting = {"voucher_type": VOUCHER_TYPE, "voucher_id": inp.number}
    return {"numbers": [], "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
