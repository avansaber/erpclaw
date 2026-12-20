"""The number lookup of the payroll import app's voucher type."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherNumbersOut

from . import tables as t


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked pay run pair's number, and the one pay run posting the asked number names. A pair of
    another type, with no row, stays out; a number no run carries answers no posting."""
    numbers: list[dict] = []
    ours = [p for p in inp.pairs if p.voucher_type == "payroll_run"]
    if ours:
        found = {row.id: row.number for row in ctx.conn.execute(
            select(t.pay_run.c.id, t.pay_run.c.number).where(
                t.pay_run.c.company_id == ctx.company_id,
                t.pay_run.c.id.in_(list({p.voucher_id for p in ours})))).all()}
        for pair in ours:
            if pair.voucher_id in found:
                numbers.append({"voucher_type": pair.voucher_type, "voucher_id": pair.voucher_id,
                                "number": found[pair.voucher_id]})
    posting = None
    if inp.number is not None:
        row = ctx.conn.execute(select(t.pay_run.c.id).where(
            t.pay_run.c.company_id == ctx.company_id, t.pay_run.c.number == inp.number)).first()
        if row is not None:
            posting = {"voucher_type": "payroll_run", "voucher_id": row.id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
SERVICES = [SERVICE]
