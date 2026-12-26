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

A freight (landed cost) has a table of its own, not a voucher row. Its posting,
the posting of its undo and the posting that moves money between the stock
accounts and cost of goods in that undo all carry the id of the freight, so all
are answered with the freight's number (LC-...), and a search by that number
finds the posting of the freight itself.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import (VoucherNumber, VoucherNumbersIn, VoucherNumbersOut, VoucherPair,
                                           VoucherPosting)

from . import tables as t

# Each voucher kind, with the voucher type its posting carries.
KINDS = {"opening": "stock_opening", "count": "stock_count", "write_off": "stock_write_off",
         "goods_received": "stock_goods_received", "move": "stock_move"}
TYPES = {v: k for k, v in KINDS.items()}
# The posting types of a freight: the freight, its undo, and the part of its undo that moves money between the stock
# accounts and cost of goods when its goods moved on.
LANDED_TYPES = ("stock_landed_cost", "stock_landed_cost:reversal", "stock_landed_cost_moved")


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
    landed = [p for p in inp.pairs if p.voucher_type in LANDED_TYPES]
    if landed:
        found_landed = {row.id: row.number
                        for named in dialect.id_filters(ctx.conn, t.landed_cost.c.id,
                                                        sorted({p.voucher_id for p in landed}))
                        for row in ctx.conn.execute(
                            select(t.landed_cost.c.id, t.landed_cost.c.number).where(
                                t.landed_cost.c.company_id == ctx.company_id, named)).all()}
        for pair in landed:
            if pair.voucher_id in found_landed:
                numbers.append({"voucher_type": pair.voucher_type, "voucher_id": pair.voucher_id,
                                "number": found_landed[pair.voucher_id]})
    posting = None
    if inp.number is not None:
        row = ctx.conn.execute(select(t.voucher.c.id, t.voucher.c.kind).where(
            t.voucher.c.company_id == ctx.company_id, t.voucher.c.number == inp.number)
        ).first()
        if row is not None:
            posting = {"voucher_type": KINDS[row.kind], "voucher_id": row.id}
        else:
            freight = ctx.conn.execute(select(t.landed_cost.c.id).where(
                t.landed_cost.c.company_id == ctx.company_id, t.landed_cost.c.number == inp.number)).first()
            if freight is not None:
                posting = {"voucher_type": LANDED_TYPES[0], "voucher_id": freight.id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
