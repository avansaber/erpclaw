"""One same-bank-line rule for statement files and feed lines.

A bank line reaches an account two ways: a statement file names it by its
number or reference, and a feed names it by its provider id. Either way, a
line whose id the same source gave before is already imported and stays out.
A line with the same amount, a date at most three days away and the same text
as a stored line of the account, or as an earlier line of the same file or
call, is a possible repeat: it still imports, and the card names the line it
may repeat. Both ways in, and the line entry, call this module, so the rule
stays one.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.text import same_text

from . import tables as t

#: How far apart, in days, two lines may be dated and still be one bank line.
WINDOW_DAYS = 3


@dataclass
class StoredLine:
    id: str
    name: str
    line_no: int
    day: dt.date
    amount: Decimal
    text: str


def may_repeat(day: dt.date, amount: Decimal, text: str,
               other_day: dt.date, other_amount: Decimal, other_text: str) -> bool:
    """Whether two lines may be one bank line: the same amount, dates at most
    three days apart, and the same text."""
    return (amount == other_amount and abs((day - other_day).days) <= WINDOW_DAYS
            and same_text(text, other_text))


def stored_provider_ids(ctx: Ctx, account_id: str, wanted: set[str]) -> set[str]:
    """The wanted provider ids already stored for the account."""
    if not wanted:
        return set()
    rows = ctx.conn.execute(select(t.statement_line.c.feed_line_id)
                            .join(t.statement,
                                  t.statement.c.id == t.statement_line.c.statement_id)
                            .where(t.statement.c.company_id == ctx.company_id,
                                   t.statement.c.account_id == account_id,
                                   t.statement_line.c.feed_line_id.in_(sorted(wanted)))
                            .distinct()).scalars()
    return {value for value in rows if value}


def stored_id_hits(ctx: Ctx, account_id: str) -> tuple[dict[str, str], dict[str, str]]:
    """The file numbers and references already stored for the account.

    Each maps to the first stored line that has it, named "{statement} line
    {n}", in statement order: oldest statement first, then line number.
    """
    rows = ctx.conn.execute(select(t.statement.c.name, t.statement.c.created_at,
                                   t.statement.c.id,
                                   t.statement_line.c.line_no,
                                   t.statement_line.c.number,
                                   t.statement_line.c.reference)
                            .join(t.statement,
                                  t.statement.c.id == t.statement_line.c.statement_id)
                            .where(t.statement.c.company_id == ctx.company_id,
                                   t.statement.c.account_id == account_id)
                            .order_by(t.statement.c.created_at, t.statement.c.id,
                                      t.statement_line.c.line_no)).all()
    numbers: dict[str, str] = {}
    references: dict[str, str] = {}
    for row in rows:
        where = f"{row.name} line {row.line_no}"
        if row.number is not None and row.number not in numbers:
            numbers[row.number] = where
        if row.reference is not None and row.reference not in references:
            references[row.reference] = where
    return numbers, references


def stored_lines(ctx: Ctx, account_id: str, first_day: dt.date,
                 last_day: dt.date) -> list[StoredLine]:
    """The account's stored lines that a new line may repeat.

    Every statement, any status, oldest statement first, then line number.
    Only dates within three days of the new lines' first and last dates are
    read: a line further away cannot pass the test.
    """
    low = min(first_day, last_day) - dt.timedelta(days=WINDOW_DAYS)
    high = max(first_day, last_day) + dt.timedelta(days=WINDOW_DAYS)
    rows = ctx.conn.execute(select(t.statement.c.name, t.statement.c.created_at,
                                   t.statement.c.id,
                                   t.statement_line.c.id.label("line_id"),
                                   t.statement_line.c.line_no, t.statement_line.c.line_date,
                                   t.statement_line.c.amount, t.statement_line.c.description)
                            .join(t.statement,
                                  t.statement.c.id == t.statement_line.c.statement_id)
                            .where(t.statement.c.company_id == ctx.company_id,
                                   t.statement.c.account_id == account_id,
                                   t.statement_line.c.line_date >= low,
                                   t.statement_line.c.line_date <= high)
                            .order_by(t.statement.c.created_at, t.statement.c.id,
                                      t.statement_line.c.line_no)).all()
    return [StoredLine(id=row.line_id, name=row.name, line_no=row.line_no,
                       day=row.line_date, amount=row.amount, text=row.description)
            for row in rows]


def find_repeat(day: dt.date, amount: Decimal, text: str,
                stored: list[StoredLine],
                earlier: list[tuple[int, dt.date, Decimal, str]]) -> str | None:
    """The line a new line may repeat, if any.

    The first stored line that passes the test, named "{statement} line {n}";
    else the first earlier line of the same call or file that passes it,
    named "line {k}" for its place in the call or in the file. Earlier lines
    count whether or not they are already imported by their id.
    """
    for cand in stored:
        if may_repeat(day, amount, text, cand.day, cand.amount, cand.text):
            return f"{cand.name} line {cand.line_no}"
    for place, other_day, other_amount, other_text in earlier:
        if may_repeat(day, amount, text, other_day, other_amount, other_text):
            return f"line {place}"
    return None
