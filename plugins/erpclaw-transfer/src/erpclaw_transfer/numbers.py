"""The number lookup of the transfer plugin's voucher types.

A transfer posts under its number itself: the voucher id IS the TR number, so
the number-of-a-posting direction has nothing to add and stays silent (its
callers keep the existing fallback, the type plus the first 8 of the number).
The posting-of-a-number direction names the transfer posting a TR number was
posted with. One read service, `voucher_numbers`, answers; the transactions
and reports plugins call it through the registry, never this module.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

VOUCHER_TYPE = "transfer"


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
    """No pair is ever answered: a transfer posting already carries its
    number. A number answers the transfer posting when one was posted with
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
