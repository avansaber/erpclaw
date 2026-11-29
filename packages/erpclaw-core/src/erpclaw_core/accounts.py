"""Shared account helpers: finding, numbering and creating accounts.

Every helper runs on the caller's transaction (`ctx.conn`) and commits
nothing. A caller that takes a number with `next_account_number` names the
company's account numbers in its range in its card's read set, so a second
card that took the same number goes stale and is made again.
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from .common import Ctx, Refusal, new_id
from .ledger import account_by_number
from .masters import _match

ROOTS = ("asset", "liability", "equity", "income", "expense")


def _company_accounts(ctx: Ctx) -> list[dict]:
    """Every account of this company: groups and leaves, live and frozen."""
    return [dict(r) for r in ctx.conn.execute(
        select(m.account).where(m.account.c.company_id == ctx.company_id)).mappings()]


def find_account(ctx: Ctx, said: str) -> dict:
    """The account the owner named: its number first, else the masters name
    match over every account, so an unknown name refuses with `account_unknown`
    and the account names as choices."""
    said = said.strip()
    rows = _company_accounts(ctx)
    for row in rows:
        if row["number"] == said:
            return row
    try:
        return _match(rows, said, "account")
    except Refusal as exc:
        if exc.code != "account_unknown":
            raise
        raise Refusal(f"I can't find an account called '{said}'.", exc.code,
                      options=list(exc.options), capability=exc.capability, **exc.data) from None


def next_account_number(ctx: Ctx, low: int, high: int, step: int = 10) -> str:
    """The first free account number from `low` to `high` in steps of `step`;
    a number counts as used when any row of this company holds it, live or
    frozen. A full range, or `low` above `high`, refuses `account_number_full`."""
    used = {row["number"] for row in _company_accounts(ctx)}
    n = low
    while n <= high:
        if str(n) not in used:
            return str(n)
        n += step
    raise Refusal(f"{low}-{high} has no free account number.", "account_number_full")


def create_account(ctx: Ctx, *, number: str, name: str, root: str, parent: str,
                   account_type: str | None) -> dict:
    """One leaf, unfrozen account under `parent`. The side is left out so the
    table default (the root's side) applies. Returns the row as a dict."""
    prow = account_by_number(ctx, parent)
    if root not in ROOTS or root != prow["root_type"]:
        raise Refusal(f"{root} is not the root of {parent}.", "account_root_mismatch")
    held = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == number)).mappings().first()
    if held is not None:
        raise Refusal(f"Account number {number} is already used by {held['name']}.", "account_number_used")
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(id=aid, company_id=ctx.company_id, number=number, name=name,
                                              root_type=root, account_type=account_type, is_group=False,
                                              parent_id=prow["id"], frozen=False))
    return dict(ctx.conn.execute(select(m.account).where(m.account.c.id == aid)).mappings().one())
