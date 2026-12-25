"""Open a closed bank statement again.

A closing stands on the closings before it: its list of what is not at the bank yet is worked out from the pairs
up to its day. So the closings of the named statement's day and of every later day open with it, and the card
names each one. Nothing is posted and no pair is touched: the statements are drafts again, and each one closes
again when its difference is 0.00 and no bank line up to its day is open.
"""
from __future__ import annotations

import json

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.payables import paying_account

from . import outstanding as o
from . import reconcile as rec
from . import tables as t

NAME = "reopen_statement"
NO_DATE = {"en": "opening a closed statement again posts nothing."}


class ReopenStatement(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The name of the closed statement to open again, e.g. january.csv. "
                                       "Every closing of its day and of later days opens with it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _counted_by(read: rec.Read, named: list[dict]) -> str:
    """A closing of another file counts the lines of this one up to its day: name the first such closing."""
    ids = {s["id"] for s in named}
    days = [ln["line_date"] for ln in read.lines.values() if ln["statement_id"] in ids]
    if not days:
        return ""
    later = [r for r in read.runs if r["statement_date"] >= min(days) and r["statement_id"] in read.statements]
    if not later:
        return ""
    first = min(later, key=lambda r: (r["statement_date"], r["created_at"], r["id"]))
    other = read.statements[first["statement_id"]]
    return (f" The closing of {other['name']} on {_day(first['statement_date'])} counts its lines up to that day: "
            f"open {other['name']} again.")


def _closed(read: rec.Read, name: str) -> dict:
    named = [s for s in read.statements.values() if s["name"] == name]
    if not named:
        raise Refusal(f"I can't find statement {name} for {read.account['number']} {read.account['name']}.",
                      "statement_unknown", field="statement")
    closed = {r["statement_id"]: r for r in read.runs}
    held = [s for s in named if s["id"] in closed]
    if not held:
        raise Refusal(f"{name} is not closed.{_counted_by(read, named)}", "not_closed", field="statement")
    return max(held, key=lambda s: (closed[s["id"]]["statement_date"], s["created_at"], s["id"]))


def _plan(ctx: Ctx, inp: ReopenStatement) -> tuple[dict, rec.Read, list[dict]]:
    account = paying_account(ctx, inp.account, field="account")
    read = rec.read_account(ctx, account)
    statement = _closed(read, inp.statement)
    by_statement = {r["statement_id"]: r for r in read.runs}
    opens = [by_statement[sid] for sid in o.opens_with(read.acc, statement["id"])]
    return account, read, opens


def _day(d) -> str:
    return f"{d.day} {d:%b %Y}"


def preview_reopen_statement(ctx: Ctx, inp: ReopenStatement) -> Preview:
    account, read, opens = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    if "Read_as" in account:
        sh.filled("account", f"{account['number']} {account['name']}", "read_as", account["Read_as"])

    def words(run) -> str:
        name = read.statements[run["statement_id"]]["name"]
        return f"{name}, closed to {_day(run['statement_date'])}, closing balance {sh.amount(run['closing_balance'])}"

    for run in opens[:rec.CARD_CAP]:
        sh.line("Opens", words(run))
    if len(opens) > rec.CARD_CAP:
        sh.line("Opens", f"and {len(opens) - rec.CARD_CAP} more")
    if len(opens) > 1:
        sh.line("Later closings", "A closing stands on the closings before it, so those of the same day and of "
                                  "later days open with it")
    sh.line("The pairs", "The pairs stay. Each statement closes again when its difference is 0.00 and no bank "
                         "line up to its day is open")
    sh.book("No ledger lines post; the closings are only opened again.")
    sh.title(f"Open {inp.statement} again")
    return Preview(sh.card(), state_token(account["id"], [(r["id"], r["statement_id"], str(r["closing_balance"]),
                                                          r["statement_date"].isoformat()) for r in opens]))


def read_set_reopen_statement(ctx: Ctx, inp: ReopenStatement) -> list[tuple[str, str]]:
    account, read, opens = _plan(ctx, inp)
    return ([("company", ctx.company_id), ("account", account["id"])]
            + [("bank_statement", sid) for sid in read.statements]
            + [("bank_reconcile_run", r["id"]) for r in read.runs])


def commit_reopen_statement(ctx: Ctx, inp: ReopenStatement, key: str) -> Result:
    account, read, opens = _plan(ctx, inp)
    for run in opens:
        audit(ctx, NAME, "bank_reconcile_run", run["id"],
              detail={k: (v if v is None or isinstance(v, (str, int)) else str(v)) for k, v in run.items()})
        ctx.conn.execute(t.run.delete().where(t.run.c.company_id == ctx.company_id, t.run.c.id == run["id"]))
        ctx.conn.execute(t.statement.update().where(
            t.statement.c.company_id == ctx.company_id, t.statement.c.id == run["statement_id"]).values(
            status="draft"))
    names = [read.statements[r["statement_id"]]["name"] for r in opens]
    head = f"{account['number']} {account['name']}"
    text = (f"{head}: {names[0]} is open again." if len(names) == 1
            else f"{head}: {len(names)} statements are open again: {', '.join(names)}.")
    return Result(text, {"opened": names})


def reopen_statement_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


REOPEN_STATEMENT_CONTRACT = WriteContract(
    NAME, "bank", "write",
    "Open a closed bank statement again. The closings of its day and of every later day open with it, because "
    "they stand on it. The card names each one. Nothing is posted and the pairs stay.",
    ReopenStatement, preview=preview_reopen_statement, commit=commit_reopen_statement,
    find_by_operation_key=reopen_statement_by_key, read_set=read_set_reopen_statement,
    moves_money=False, no_date_reason=NO_DATE, policy_class="ask", amounts=())

CONTRACTS = [REOPEN_STATEMENT_CONTRACT]
SERVICES: list = []

DECLARES = {
    "tool_areas": {NAME: {"area": "bank", "place": 56}},
}
