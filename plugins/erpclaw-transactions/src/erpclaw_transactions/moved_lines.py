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

from .recategorize import _prior_recategorize_journal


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
