"""`lock_periods`: lock the books through the last day of a period, on an approved card.

Odoo's lock date rule (`res.company` `fiscalyear_lock_date`): one date, and
everything on or before it is locked. Here the date is a period's last day,
and every open period of the company that ends on or before it becomes
locked; nothing is posted.

The preview finds those periods read only, by the rules of the engine's
`ledger.lock_through` (the same codes; the same sentences, except that a
suggested period end is never in the future), and refuses first a day in the
future (`future_date`) and last a lock that would lock nothing
(`nothing_to_lock`). The commit calls `ledger.lock_through`, which checks again
under its locks; the plugin never writes a period itself.

Approval needs the `close_period` right, as closing a year does: the commit
checks it on the person who approves.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, principals
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract

RIGHT = "close_period"

# The order of lock_through: closed, then locked, then open, in date order.
_LOCKEDNESS = {"open": 0, "locked": 1, "closed": 2}


class LockPeriods(Input):
    through: dt.date = Field(
        description="The last day to lock, YYYY-MM-DD; it is the last day of a period, e.g. 2026-11-30.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Locking periods posts nothing, so it takes no date."""
        return True


def _day(value: dt.date) -> str:
    return f"{value:%d %b %Y}"


def _periods(ctx: Ctx) -> list[dict]:
    """Every period of the company, in date order, as `lock_through` reads them."""
    fp = m.fiscal_period
    return [dict(r) for r in ctx.conn.execute(select(fp).where(
        fp.c.company_id == ctx.company_id).order_by(fp.c.start_date)).mappings()]


def _not_a_period_end(ctx: Ctx, rows: list[dict], through: dt.date) -> Refusal:
    """`lock_through`'s refusal for a day that ends no period, offering only period ends that are not in the
    future (its own sentence when both of its choices have passed)."""
    holding = next((r for r in rows if r["start_date"] <= through <= r["end_date"]), None)
    if holding is None:
        return Refusal(f"There is no accounting period for {through.isoformat()}.", "no_period")
    before = [r for r in rows if r["end_date"] < holding["start_date"]]
    choices = []
    if holding["end_date"] <= ctx.today:
        choices.append(f"through {holding['end_date']:%d %B %Y}, the end of that period")
    if before and before[-1]["end_date"] <= ctx.today:
        choices.append(f"through {before[-1]['end_date']:%d %B %Y}")
    if not choices:
        return Refusal("The books freeze through the end of a period, and no period has ended yet.",
                       "freeze_not_period_end")
    return Refusal(f"The books freeze through the end of a period: {', or '.join(choices)}.",
                   "freeze_not_period_end")


def plan(ctx: Ctx, through: dt.date) -> tuple[list[dict], list[dict]]:
    """Every period of the company, and the periods a lock through `through` locks, in date order, read only;
    refuses as the card refuses."""
    if through > ctx.today:
        raise Refusal(f"{_day(through)} is in the future; the books lock only through today or an earlier day.",
                      "future_date")
    rows = _periods(ctx)
    if not any(r["end_date"] == through for r in rows):
        raise _not_a_period_end(ctx, rows, through)
    after = [_LOCKEDNESS["locked"] if r["end_date"] <= through and r["status"] == "open" else _LOCKEDNESS[r["status"]]
             for r in rows]
    if any(a < b for a, b in zip(after, after[1:])):
        raise Refusal("That freeze would leave an open period before a locked one; locks run forward in order.",
                      "freeze_gap")
    targets = [r for r in rows if r["end_date"] <= through and r["status"] == "open"]
    if not targets:
        raise Refusal(f"Every period through {_day(through)} is already locked or closed; nothing is left to lock.",
                      "nothing_to_lock")
    return rows, targets


def _period_label(period: dict) -> str:
    """A period as the owner names it: its month when it is one calendar month, else its first and last day."""
    start, end = period["start_date"], period["end_date"]
    following = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    if start.day == 1 and end == following - dt.timedelta(days=1):
        return f"{start:%b %Y}"
    return f"{_day(start)} to {_day(end)}"


def _counted(count: int) -> str:
    return f"{count} period" if count == 1 else f"{count} periods"


def preview_lock(ctx: Ctx, inp: LockPeriods) -> Preview:
    rows, targets = plan(ctx, inp.through)
    sh = Shown(ctx.currency)
    sh.line("Through", _day(inp.through))
    sh.line("Periods", f"{_counted(len(targets))} to lock, {_day(targets[0]['start_date'])} "
                       f"to {_day(targets[-1]['end_date'])}")
    for period in targets:
        sh.line(_period_label(period), f"{_day(period['start_date'])} to {_day(period['end_date'])}")
    sh.book("Nothing is posted.")
    sh.warning("Nothing can be posted into a locked period, and no action unlocks it.")
    sh.title("Lock periods")
    token = hashlib.sha256("|".join(
        [inp.through.isoformat()] + [f"{r['id']}:{r['status']}" for r in rows]).encode()).hexdigest()
    return Preview(sh.card(), token)


def read_set_lock(ctx: Ctx, inp: LockPeriods) -> list[tuple[str, str]]:
    """Every period of the company: which periods lock, and whether a gap is left, depend on all of them."""
    return [("company", ctx.company_id)] + [("fiscal_period", r["id"]) for r in _periods(ctx)]


def _approver(ctx: Ctx) -> dict:
    """The person who approves: the commit runs as them, from the claimed card's id, never by name."""
    from erpclaw_core.approvals import approver

    who = approver(ctx)
    if who is None:
        raise Refusal("Locking periods needs an approved card.", "not_approved")
    return who


def _result(through: dt.date, locked: list[dict]) -> Result:
    text = (f"Locked {_counted(len(locked))}, {_day(locked[0]['start_date'])} to {_day(locked[-1]['end_date'])}. "
            f"The books are locked through {_day(through)}.")
    return Result(text, {"through": through.isoformat(), "locked": len(locked)})


def commit_lock(ctx: Ctx, inp: LockPeriods, key: str) -> Result:
    principals.require(ctx.conn, _approver(ctx), ctx.company_id, RIGHT)
    _, targets = plan(ctx, inp.through)
    count = ledger.lock_through(ctx, inp.through)
    if count != len(targets):  # the card's periods are not the ones the books locked: nothing is saved
        raise Refusal("The periods changed since this card was made; ask again.", "document_changed")
    return _result(inp.through, targets)


def lock_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed lock by its operation key, from its outcome row (a period carries no key)."""
    outcome = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id)).mappings().first()
    if outcome is None or outcome["status"] != "committed":
        return None
    card = ctx.conn.execute(select(m.approval.c.contract).where(
        m.approval.c.id == outcome["approval_id"])).scalar_one_or_none()
    if card != "lock_periods":
        return None
    stored = json.loads(outcome["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


CONTRACT = WriteContract(
    "lock_periods", "year_end", "write",
    "Lock every open accounting period that ends on or before the given day, so nothing more can be posted "
    "into it.",
    LockPeriods, preview=preview_lock, commit=commit_lock, find_by_operation_key=lock_by_key,
    read_set=read_set_lock, moves_money=False,
    no_date_reason={"en": "locking periods posts nothing to the books."})
