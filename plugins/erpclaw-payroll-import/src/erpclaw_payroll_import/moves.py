"""Which lines of which entries stand moved to another account.

Read from the books' own kept approvals of each recategorize, so a move is seen also while the Transactions app is
off. A move whose journal was reversed no longer counts.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx

MOVE_CONTRACT = "recategorize_transaction"
NEW_ACCOUNT_LINE = 2  # the line of a move journal that holds the moved amount on the new account


@dataclass
class Move:
    number: str  # the move journal
    posting_id: str
    seq: int  # the move journal's posting number: a later move has a higher one


@dataclass
class Moves:
    of_entry: dict[str, list[Move]] = field(default_factory=dict)  # by the posting whose line a standing move took
    journals: set[str] = field(default_factory=set)  # the postings that are move journals themselves


def kept_moves(ctx: Ctx) -> Moves:
    approval, outcome, p = m.approval, m.operation_outcome, m.posting
    rows = ctx.conn.execute(select(approval.c.read_set_json, p.c.id, p.c.voucher_id, p.c.seq)
        .join(outcome, outcome.c.approval_id == approval.c.id)
        .join(p, (p.c.operation_key == approval.c.operation_key) & (p.c.company_id == approval.c.company_id))
        .where(approval.c.company_id == ctx.company_id, outcome.c.company_id == ctx.company_id,
               approval.c.contract == MOVE_CONTRACT, outcome.c.status == "committed")
        .order_by(p.c.seq)).all()
    undone = set(ctx.conn.execute(select(p.c.reverses_posting_id).where(
        p.c.company_id == ctx.company_id, p.c.reverses_posting_id.is_not(None))).scalars())
    moves = Moves()
    for read_set, journal_id, number, seq in rows:
        moves.journals.add(journal_id)
        if journal_id in undone:
            continue
        for kind, row_id in (pair[:2] for pair in json.loads(read_set)):
            if kind == "posting":
                moves.of_entry.setdefault(row_id, []).append(Move(number, journal_id, seq))
    return moves
