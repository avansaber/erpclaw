"""Which recategorize journals moved a line of a posting: the read another app asks before it reverses its document.

Reversing a posting whose line a recategorize moved would mirror the line on its old account while the moved amount
stays on the new one, so the old account would go below zero by it. The app that owns the document refuses instead,
naming the journal; this read finds it by the move's own link (the original posting and its line in the move's read
set), as the recategorize card finds an earlier move, never by the memo. A move whose journal was reversed is not
named: the reversal already put the line back on its old account.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from .recategorize import NEW_ACCOUNT_LINE, _moves_of, _prior_recategorize_journal, line_chain


class MoveJournalsIn(ServiceModel):
    posting_id: str


class MoveJournalsOut(ServiceModel):
    journals: list[str] = Field(default_factory=list)


def move_journals_fn(ctx: Ctx, inp: MoveJournalsIn) -> dict:
    """The numbers of the recategorize journals that moved a line of the posting and still stand, each once, in line
    order."""
    out: list[str] = []
    for entry_id in ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.posting_id == inp.posting_id).order_by(m.ledger_entry.c.line_no)).scalars():
        number = _prior_recategorize_journal(ctx, inp.posting_id, entry_id)
        if number is not None and number not in out:
            out.append(number)
    return {"journals": out}


SERVICE = Service("move_journals", "read", MoveJournalsIn, MoveJournalsOut, move_journals_fn)


class LineIn(ServiceModel):
    posting_id: str
    line: int


class LineMove(ServiceModel):
    journal: str
    account_id: str


class UndoStep(ServiceModel):
    journal: str
    posting_id: str


class LineMovesOut(ServiceModel):
    moves: list[LineMove] = Field(default_factory=list)
    undo: list[UndoStep] = Field(default_factory=list)
    moved_on: str | None = None  # ISO


def _undo_order(ctx: Ctx, journal: str, posting_id: str, steps: list[dict]) -> None:
    """Add the journal to the steps after every standing move of one of its own lines: an undo is refused while such a
    move stands."""
    for entry_id in ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.company_id == ctx.company_id,
            m.ledger_entry.c.posting_id == posting_id).order_by(m.ledger_entry.c.line_no)).scalars().all():
        number = _prior_recategorize_journal(ctx, posting_id, entry_id)
        if number is not None:
            _undo_order(ctx, number, ctx.conn.execute(select(m.posting.c.id).where(
                m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "journal",
                m.posting.c.voucher_id == number)).scalar_one(), steps)
    steps.append({"journal": journal, "posting_id": posting_id})


def line_moves_fn(ctx: Ctx, inp: LineIn) -> dict:
    """The standing moves of one ledger line, first to last: each journal and the account it took the amount to. Also
    the journals to undo, in order, to put the line back, and the date of the moves."""
    found = _moves_of(ctx, inp.posting_id, inp.line)
    if not found:
        return {"moves": [], "undo": [], "moved_on": None}
    moves = [{"journal": number, "account_id": ctx.conn.execute(select(m.ledger_entry.c.account_id).where(
        m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.posting_id == posting_id,
        m.ledger_entry.c.line_no == NEW_ACCOUNT_LINE)).scalar_one()} for number, posting_id in found]
    steps: list[dict] = []
    _undo_order(ctx, *found[0], steps)
    moved_on = ctx.conn.execute(select(m.posting.c.posting_date).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == found[0][1])).scalar_one()
    return {"moves": moves, "undo": steps, "moved_on": moved_on.isoformat()}


LINE_SERVICE = Service("line_moves", "read", LineIn, LineMovesOut, line_moves_fn)


class ChainLine(ServiceModel):
    posting_id: str
    line: int


class LineChainOut(ServiceModel):
    lines: list[ChainLine]


def line_chain_fn(ctx: Ctx, inp: LineIn) -> dict:
    """Every ledger line that has held the amount of this one, first to last, the line itself included."""
    return {"lines": [{"posting_id": posting_id, "line": line}
                      for posting_id, line in line_chain(ctx, inp.posting_id, inp.line)]}


CHAIN_SERVICE = Service("line_chain", "read", LineIn, LineChainOut, line_chain_fn)
