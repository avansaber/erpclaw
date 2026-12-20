"""Resolve service visit part vouchers in both directions."""
from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherNumbersOut

from .tables import visit

ISSUE_VOUCHER = "maint_visit_issue"
REVERSAL_VOUCHER = "maint_visit_issue:reversal"


def voucher_numbers(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Give the MSV number for a service visit parts posting and the issue posting for an MSV number."""
    issued = select(visit.c.id, visit.c.number, visit.c.status).where(
        visit.c.company_id == ctx.company_id, visit.c.issue_posting_id.is_not(None))
    pairs = [pair for pair in inp.pairs if pair.voucher_type in (ISSUE_VOUCHER, REVERSAL_VOUCHER)]
    numbers = []
    if pairs:
        found = {row.id: row for row in ctx.conn.execute(
            issued.where(visit.c.id.in_({pair.voucher_id for pair in pairs})))}
        numbers = [{"voucher_type": p.voucher_type, "voucher_id": p.voucher_id, "number": found[p.voucher_id].number}
                   for p in pairs if p.voucher_id in found
                   and (p.voucher_type == ISSUE_VOUCHER or found[p.voucher_id].status == "cancelled")]
    posting = None
    if inp.number is not None:
        row = ctx.conn.execute(issued.where(visit.c.number == inp.number)).first()
        if row is not None:
            posting = {"voucher_type": ISSUE_VOUCHER, "voucher_id": row.id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers)
