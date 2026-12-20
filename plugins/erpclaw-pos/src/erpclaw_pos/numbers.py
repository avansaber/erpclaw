"""Resolve postings for cash rounding and counted differences."""
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherNumbersOut

from . import tables as t


def voucher_numbers(ctx, inp):
    numbers, posting = [], None
    for kind, table in (("pos_rounding", t.sale), ("pos_session_close", t.session), ("pos_rounding", t.sale_return)):
        ids = [p.voucher_id for p in inp.pairs if p.voucher_type == kind]
        if not ids and not inp.number:
            continue
        query = select(table.c.id, table.c.number).join(models.posting, (
            (models.posting.c.company_id == table.c.company_id) & (models.posting.c.voucher_id == table.c.id)
            & (models.posting.c.voucher_type == kind))).where(table.c.company_id == ctx.company_id)
        for row in ctx.conn.execute(query.where(table.c.id.in_(ids) | (table.c.number == inp.number))):
            pair = {"voucher_type": kind, "voucher_id": row.id}
            if row.id in ids:
                numbers.append({**pair, "number": row.number})
            if row.number == inp.number:
                posting = pair
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers)
