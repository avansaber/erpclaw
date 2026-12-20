"""The number lookup of the manufacturing plugin's voucher types.

A kit build or unbuild, and a work order completion, posts under its internal voucher id, never its number, so the
books need both ways between the two: the number of a posting (for the general ledger, the transaction list and
the recategorize card) and the posting of a number (so a number the owner names finds it). One read service,
`voucher_numbers`, answers both; the transactions and reports plugins call it through the registry, never this
module. A completion carries its work order's number; that number names the order's first completion.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service
from erpclaw_core.voucher_numbers import (
    VoucherNumber as VoucherNumber,
    VoucherNumbersIn,
    VoucherNumbersOut,
    VoucherPair as VoucherPair,
    VoucherPosting as VoucherPosting,
)

from . import tables as t

BUILD, UNBUILD, COMPLETION = "mfg_kit_build", "mfg_kit_unbuild", "mfg_completion"
TABLES = {BUILD: t.kit_build, UNBUILD: t.kit_unbuild}


def _completion_numbers(ctx: Ctx, ids: list[str]) -> dict[str, str]:
    """Each completion's work order number, by the completion's voucher id."""
    c, w = t.work_order_completion, t.work_order
    return dict(ctx.conn.execute(select(c.c.id, w.c.number).join(w, w.c.id == c.c.order_id).where(
        c.c.company_id == ctx.company_id, c.c.id.in_(ids))).all())


def _first_completion(ctx: Ctx, number: str) -> str | None:
    """The first completion of the work order the number names, or None."""
    c, w = t.work_order_completion, t.work_order
    return ctx.conn.execute(select(c.c.id).join(w, w.c.id == c.c.order_id).where(
        w.c.company_id == ctx.company_id, w.c.number == number).order_by(c.c.completion_no).limit(1)).scalar()


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked kit or completion pair's number, and the one posting the asked number names. A pair of another
    type, or with no row of ours, stays out; a number no voucher of ours carries answers no posting."""
    numbers: list[dict] = []
    for vtype, table in TABLES.items():
        ids = list({p.voucher_id for p in inp.pairs if p.voucher_type == vtype})
        if not ids:
            continue
        found = dict(ctx.conn.execute(select(table.c.id, table.c.number).where(
            table.c.company_id == ctx.company_id, table.c.id.in_(ids))).all())
        numbers += [{"voucher_type": vtype, "voucher_id": p.voucher_id, "number": found[p.voucher_id]}
                    for p in inp.pairs if p.voucher_type == vtype and p.voucher_id in found]
    ids = list({p.voucher_id for p in inp.pairs if p.voucher_type == COMPLETION})
    if ids:
        found = _completion_numbers(ctx, ids)
        numbers += [{"voucher_type": COMPLETION, "voucher_id": p.voucher_id, "number": found[p.voucher_id]}
                    for p in inp.pairs if p.voucher_type == COMPLETION and p.voucher_id in found]
    posting = None
    if inp.number is not None:
        for vtype, table in TABLES.items():
            row = ctx.conn.execute(select(table.c.id).where(
                table.c.company_id == ctx.company_id, table.c.number == inp.number)).first()
            if row is not None:
                posting = {"voucher_type": vtype, "voucher_id": row.id}
                break
        if posting is None:
            first = _first_completion(ctx, inp.number)
            if first is not None:
                posting = {"voucher_type": COMPLETION, "voucher_id": first}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
