"""The bank plugin's unlink service: the undo of a payment leaves its bank line.

A reversed voucher leaves the bank lines it was paired with; a pair is not a
ledger entry, so the append-only ledger is untouched. The reversals call this
service in their approved commit.

An undo never changes a closing. A pair that a closing counts stays, and so
does that closing: the undone line and its undo then wait on the list of the
next card. Any other pair of the voucher is deleted, and the bank line is
"matched" only when what is left of its pairs makes the whole line, else it
is open again with its rest. A link that a person set between two books lines
(`bank_set_against`) is deleted when one of its two lines is a line of the
voucher: the other line is back on the list. Before each delete, in the same
transaction, the full row and the number of the voucher go to audit_log.
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import Field
from sqlalchemy import or_, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, audit
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import to_decimal

from . import outstanding as rule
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
    runs: int = Field(ge=0, description="Reconcile runs deleted. Always 0: an undo leaves a closing alone.")
    kept: int = Field(default=0, ge=0, description="Bank line links that a closing counts, which stay.")
    against: int = Field(default=0, ge=0, description="Set-against links deleted.")


def _posting_ids(ctx: Ctx, inp: UnlinkVoucherIn) -> list[str]:
    rows = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.voucher_type == inp.voucher_type,
        m.posting.c.voucher_id == inp.voucher_id)).scalars()
    return list(rows)


def _closings(ctx: Ctx, account_id: str) -> tuple[rule.Closing, ...]:
    rows = ctx.conn.execute(select(t.run).where(
        t.run.c.company_id == ctx.company_id, t.run.c.account_id == account_id).order_by(
        t.run.c.created_at, t.run.c.id)).mappings().all()
    return tuple(rule.Closing(r["statement_id"], r["statement_date"], to_decimal(r["closing_balance"]),
                              r["created_at"], r["lines_to"] is None, None, r["lines_to"]) for r in rows)


def _bank_line(ctx: Ctx, line_id: str) -> tuple[rule.Account, dict]:
    """The bank line with the pairs it holds now, and the closings of its account, as the plain data of the rule."""
    line = dict(ctx.conn.execute(select(t.statement_line).where(
        t.statement_line.c.company_id == ctx.company_id,
        t.statement_line.c.id == line_id)).mappings().one())
    statement = dict(ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.id == line["statement_id"])).mappings().one())
    pairs = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.statement_line_id == line_id).order_by(
        t.link.c.id)).mappings().all()
    kept = tuple(rule.Pair((p["posting_id"], p["books_line_no"]), to_decimal(p["allocated_amount"]), p["pair_kind"])
                 for p in pairs)
    bank = rule.BankLine(line_id, statement["id"], line["line_no"], line["line_date"], to_decimal(line["amount"]),
                         line["added_at"] or statement["created_at"], kept)
    acc = rule.Account(Decimal(0), line["line_date"], (), (bank,),
                       (rule.Statement(statement["id"], statement["created_at"], statement["status"] == "reconciled"),),
                       _closings(ctx, statement["account_id"]))
    return acc, line


def unlink_voucher(ctx: Ctx, inp: UnlinkVoucherIn) -> dict:
    """Leave the bank lines of the voucher's posting. A pair that a closing counts stays, with its closing: an
    undo never changes a closing. Any other pair is deleted, and its bank line is "matched" only when the pairs
    left make the whole line. A set-against link of one of its lines is deleted. No row, nothing touched."""
    none = {"links": 0, "runs": 0, "kept": 0, "against": 0}
    postings = _posting_ids(ctx, inp)
    if not postings:
        return none
    links = [dict(r) for r in ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id,
        t.link.c.posting_id.in_(postings)).order_by(t.link.c.id)).mappings()]
    against = [dict(r) for r in ctx.conn.execute(select(t.set_against).where(
        t.set_against.c.company_id == ctx.company_id,
        or_(t.set_against.c.posting_id_a.in_(postings),
            t.set_against.c.posting_id_b.in_(postings))).order_by(t.set_against.c.id)).mappings()]
    delete, kept = [], 0
    for row in links:
        acc, _line = _bank_line(ctx, row["statement_line_id"])
        if rule.counted(acc, row["statement_line_id"]):
            kept += 1
        else:
            delete.append(row)
    for row in delete:
        audit(ctx, "unlink_voucher", "bank_line_link", row["id"], detail={**row, "number": inp.number})
        ctx.conn.execute(t.link.delete().where(
            t.link.c.company_id == ctx.company_id, t.link.c.id == row["id"]))
    for row in against:
        audit(ctx, "unlink_voucher", "bank_set_against", row["id"], detail={**row, "number": inp.number})
        ctx.conn.execute(t.set_against.delete().where(
            t.set_against.c.company_id == ctx.company_id, t.set_against.c.id == row["id"]))
    for line_id in sorted({row["statement_line_id"] for row in delete}):
        acc, line = _bank_line(ctx, line_id)
        status = rule.status_of(acc, line_id)
        if line["status"] != status:
            ctx.conn.execute(t.statement_line.update().where(
                t.statement_line.c.company_id == ctx.company_id,
                t.statement_line.c.id == line_id).values(status=status))
    return {"links": len(delete), "runs": 0, "kept": kept, "against": len(against)}


UNLINK_VOUCHER = Service("unlink_voucher", "write", UnlinkVoucherIn, UnlinkVoucherOut, unlink_voucher)
