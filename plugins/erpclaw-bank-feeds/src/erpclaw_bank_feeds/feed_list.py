"""List the staged bank feed lines, and count the ones ready to import.

`list_feed_lines` shows each staged line with its date, amount, provider
account, binding and state, newest first. `due_work` counts the staged lines
of bound accounts for the shared morning run; it reads the state tables only
and never calls out.
"""
from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel
from erpclaw_core.declarations import DueWork, ToolPlace
from erpclaw_core.money import fmt

from . import tables as t

NAME = "list_feed_lines"

DESCRIPTION = ("List staged bank feed lines with their date, amount, provider account, "
               "binding and state, newest first.")


class ListFeedLines(Input):
    state: Literal["staged", "imported", "skipped"] | None = Field(
        default=None, description="Only lines in this state.")
    bank_account: str | None = Field(
        default=None, min_length=1, max_length=20,
        description="Only lines bound to the bank account with this number.")


def _bank_account_id(ctx: Ctx, number: str) -> str:
    row = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.number == number)).first()
    if row is None:
        raise Refusal("That bank account is not in these books.", "account_unknown")
    return row[0]


def run_list_feed_lines(ctx: Ctx, inp: ListFeedLines) -> Result:
    """The staged lines, newest first, with each line's binding and state."""
    query = (select(t.staged_line, t.account_map.c.name.label("provider_name"),
                    m.account.c.number.label("bank_number"))
             .join(t.account_map,
                   (t.account_map.c.company_id == t.staged_line.c.company_id)
                   & (t.account_map.c.connection_id == t.staged_line.c.connection_id)
                   & (t.account_map.c.provider_account_id
                      == t.staged_line.c.provider_account_id))
             .join(m.account,
                   (m.account.c.company_id == t.account_map.c.company_id)
                   & (m.account.c.id == t.account_map.c.bank_account_id), isouter=True)
             .where(t.staged_line.c.company_id == ctx.company_id)
             .order_by(t.staged_line.c.line_date.desc(),
                       t.staged_line.c.provider_account_id,
                       t.staged_line.c.provider_line_id))
    if inp.state is not None:
        query = query.where(t.staged_line.c.state == inp.state)
    if inp.bank_account is not None:
        query = query.where(t.account_map.c.bank_account_id
                            == _bank_account_id(ctx, inp.bank_account))
    rows = list(ctx.conn.execute(query).mappings())
    lines = [{"date": row["line_date"].isoformat(), "amount": f"{row['amount']:f}",
              "description": row["description"], "account": row["provider_name"],
              "bank_account": row["bank_number"], "state": row["state"],
              "statement": row["statement_name"]} for row in rows]
    data = {"lines": lines, "count": len(lines)}
    word = "line" if len(lines) == 1 else "lines"
    text = f"{len(lines)} bank feed {word}."
    for row in rows:
        text += (f"\n{row['line_date'].isoformat()} {fmt(row['amount'], row['currency'])} "
                 f"{row['currency']} {row['description']} ({row['provider_name']}, "
                 f"{row['bank_number'] or 'unbound'}, {row['state']}).")
    return Result(text, data, [], [])


class DueWorkIn(ServiceModel):
    date: dt.date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_work_fn(ctx: Ctx, inp: DueWorkIn) -> dict:
    """The staged lines of bound accounts: the import card needs a bank account, so a
    line only counts once its provider account is bound."""
    count = ctx.conn.execute(select(func.count()).select_from(t.staged_line).join(
        t.account_map,
        (t.account_map.c.company_id == t.staged_line.c.company_id)
        & (t.account_map.c.connection_id == t.staged_line.c.connection_id)
        & (t.account_map.c.provider_account_id == t.staged_line.c.provider_account_id)).where(
            t.staged_line.c.company_id == ctx.company_id,
            t.staged_line.c.state == "staged",
            t.account_map.c.bank_account_id.is_not(None))).scalar() or 0
    if count == 0:
        return {"count": 0, "summary": "No bank lines to import."}
    if count == 1:
        return {"count": 1, "summary": "1 bank line to import."}
    return {"count": count, "summary": f"{count} bank lines to import."}


LIST_FEED_LINES_CONTRACT = Contract(
    NAME, "bank_feeds", "read", DESCRIPTION, ListFeedLines, run=run_list_feed_lines)

DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)

CONTRACTS = [LIST_FEED_LINES_CONTRACT]
SERVICES = [DUE_WORK]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="bank_feeds", place=710)},
    "due_work": [DueWork(service="due_work", batches=[])],
}
