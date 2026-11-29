"""The bank plugin's unlink service: the undo of a payment unlinks its bank line.

ERPNext removes a cancelled voucher from every bank transaction on cancel
(`remove_from_bank_transaction`); a reconciliation match is not a ledger
entry, so the append-only ledger is untouched. The three payment reversals
call this service in their approved commit. It deletes every bank line link
of the reversed voucher's posting, unmatches each statement line left with
no link, and drops the reconcile run and reopens the statement of every
statement that link had reconciled. Before each delete, in the same
transaction, it writes the full row and the payment's number to audit_log.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, audit
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t


class UnlinkVoucherIn(ServiceModel):
    voucher_type: str = Field(min_length=1, max_length=60,
                              description="The reversed voucher's type, e.g. sales_payment.")
    voucher_id: str = Field(min_length=1, max_length=36,
                            description="The reversed voucher's id (a tax payment's number).")
    number: str = Field(min_length=1, max_length=40,
                        description="The reversed voucher's number, written to the audit rows.")


class UnlinkVoucherOut(ServiceModel):
    links: int = Field(ge=0, description="Bank line links deleted.")
    runs: int = Field(ge=0, description="Reconcile runs deleted.")


def _posting_ids(ctx: Ctx, inp: UnlinkVoucherIn) -> list[str]:
    rows = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.voucher_type == inp.voucher_type,
        m.posting.c.voucher_id == inp.voucher_id)).scalars()
    return list(rows)


def unlink_voucher(ctx: Ctx, inp: UnlinkVoucherIn) -> dict:
    """Delete every bank line link of the voucher's posting, unmatch the
    statement lines left with no link, and reopen every statement the link
    had reconciled. No link means nothing stored, and no bank row is touched."""
    postings = _posting_ids(ctx, inp)
    if not postings:
        return {"links": 0, "runs": 0}
    links = [dict(r) for r in ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id,
        t.link.c.posting_id.in_(postings)).order_by(t.link.c.id)).mappings()]
    if not links:
        return {"links": 0, "runs": 0}
    for row in links:
        audit(ctx, "unlink_voucher", "bank_line_link", row["id"],
              detail={**row, "number": inp.number})
        ctx.conn.execute(t.link.delete().where(
            t.link.c.company_id == ctx.company_id, t.link.c.id == row["id"]))
    line_ids = sorted({row["statement_line_id"] for row in links})
    for line_id in line_ids:
        left = ctx.conn.execute(select(func.count()).select_from(t.link).where(
            t.link.c.statement_line_id == line_id)).scalar()
        if not left:
            ctx.conn.execute(t.statement_line.update().where(
                t.statement_line.c.company_id == ctx.company_id,
                t.statement_line.c.id == line_id,
                t.statement_line.c.status == "matched").values(status="unmatched"))
    statement_ids = sorted(ctx.conn.execute(select(t.statement_line.c.statement_id).where(
        t.statement_line.c.company_id == ctx.company_id,
        t.statement_line.c.id.in_(line_ids)).distinct()).scalars())
    runs = 0
    for statement_id in statement_ids:
        statement = ctx.conn.execute(select(t.statement).where(
            t.statement.c.company_id == ctx.company_id,
            t.statement.c.id == statement_id)).mappings().first()
        if statement is None or statement["status"] != "reconciled":
            continue
        run = ctx.conn.execute(select(t.run).where(
            t.run.c.company_id == ctx.company_id,
            t.run.c.statement_id == statement_id)).mappings().first()
        if run is not None:
            row = dict(run)
            audit(ctx, "unlink_voucher", "bank_reconcile_run", row["id"],
                  detail={**row, "number": inp.number})
            ctx.conn.execute(t.run.delete().where(
                t.run.c.company_id == ctx.company_id, t.run.c.id == row["id"]))
            runs += 1
        ctx.conn.execute(t.statement.update().where(
            t.statement.c.company_id == ctx.company_id,
            t.statement.c.id == statement_id).values(status="draft"))
    return {"links": len(links), "runs": runs}


UNLINK_VOUCHER = Service("unlink_voucher", "write", UnlinkVoucherIn, UnlinkVoucherOut, unlink_voucher)
