"""Shared report helpers: periods, accounts, sums, roll-up and text."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.ledger import CLOSING
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of, period_for

ZERO = Decimal("0")


def fy_start_month(ctx: Ctx) -> int:
    return ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()


def resolve_period(ctx: Ctx, inp) -> Period:
    if inp.period is None:
        co = fy_start_month(ctx)
        start, _ = fiscal_year_bounds(fiscal_year_of(ctx.today, co), co)
        return Period(start, ctx.today, "this year")
    try:
        return period_for(inp.period.kind, ctx.today, fy_start_month(ctx),
                          year=inp.period.year, start=inp.period.start, end=inp.period.end)
    except Refusal as exc:
        if exc.code == "bad_period":
            raise Refusal(exc.message, "invalid_period") from None
        raise


def resolve_as_of(ctx: Ctx, inp) -> tuple[date, bool]:
    target = inp.as_of if inp.as_of is not None else ctx.today
    if target > ctx.today:
        return ctx.today, True
    return target, False


def load_accounts(ctx: Ctx, roots) -> list[dict]:
    if roots is None:
        q = select(m.account).where(
            m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)
    else:
        if isinstance(roots, str):
            roots = [roots]
        roots = list(roots)
        q = select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.root_type.in_(roots)).order_by(m.account.c.number)
    return [dict(r) for r in ctx.conn.execute(q).mappings()]


def depths(accounts) -> dict:
    by_id = {a["id"]: a for a in accounts}
    out: dict[str, int] = {}

    def depth(account) -> int:
        aid = account["id"]
        if aid in out:
            return out[aid]
        parent = account.get("parent_id")
        if not parent or parent not in by_id:
            out[aid] = 0
        else:
            out[aid] = depth(by_id[parent]) + 1
        return out[aid]

    for account in accounts:
        depth(account)
    return out


def leaf_sums(ctx: Ctx, ids, start, end, exclude_closing=True) -> dict:
    ids = list(ids)
    if not ids:
        return {}
    le, p = m.ledger_entry, m.posting
    q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit,
                p.c.voucher_type)
         .join(p, p.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(ids),
                p.c.posting_date >= start, p.c.posting_date <= end))
    out: dict[str, tuple[Decimal, Decimal]] = {aid: (ZERO, ZERO) for aid in ids}
    for row in ctx.conn.execute(q).all():
        if exclude_closing and row.voucher_type == CLOSING:
            continue
        debit, credit = out[row.account_id]
        out[row.account_id] = (debit + row.functional_debit, credit + row.functional_credit)
    return out


def roll_up(accounts, sums):
    d = depths(accounts)
    by_id = {a["id"]: a for a in accounts}
    for account in sorted(accounts, key=lambda a: d.get(a["id"], 0), reverse=True):
        pid = account.get("parent_id")
        if not pid or pid not in by_id:
            continue
        child = sums.get(account["id"])
        if child is None:
            continue
        if isinstance(child, (tuple, list)) and len(child) == 2:
            parent = sums.get(pid, (ZERO, ZERO))
            if isinstance(parent, (tuple, list)) and len(parent) == 2:
                sums[pid] = (parent[0] + child[0], parent[1] + child[1])
            else:
                sums[pid] = (parent + child[0] - child[1]) if isinstance(parent, Decimal) else (child[0], child[1])
        else:
            sums[pid] = sums.get(pid, ZERO) + child
    return sums


def flip(root, value):
    if root in ("liability", "equity", "income"):
        return -value
    return value


def drop_zero(accounts, values) -> list:
    by_id = {a["id"]: a for a in accounts}
    keep: set[str] = set()

    def nonzero(value) -> bool:
        if value is None:
            return False
        if isinstance(value, (tuple, list)):
            return any(v != 0 for v in value)
        return value != 0

    for account in accounts:
        if not nonzero(values.get(account["id"])):
            continue
        keep.add(account["id"])
        current = account
        while current.get("parent_id") and current["parent_id"] in by_id:
            pid = current["parent_id"]
            keep.add(pid)
            current = by_id[pid]
    return sorted([a for a in accounts if a["id"] in keep], key=lambda a: a["number"])


def tail(total, shown) -> str:
    if total <= shown:
        return ""
    return f"plus {total - shown} more rows."


def zero_text() -> str:
    return "No entries in that period."
