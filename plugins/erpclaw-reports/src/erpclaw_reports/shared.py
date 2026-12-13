"""Shared report helpers: periods, accounts, sums, roll-up and text."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.accounts import merged_ids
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


def is_merged(account) -> bool:
    """True for an account merged into another (it points at the account that counts its lines)."""
    return bool(account.get("merged_into_id"))


def load_all_accounts(ctx: Ctx) -> list[dict]:
    """Every account of the company, merged ones included, by number."""
    q = select(m.account).where(
        m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)
    return [dict(r) for r in ctx.conn.execute(q).mappings()]


def load_accounts(ctx: Ctx, roots) -> list[dict]:
    """The accounts a report shows rows for: every account of the given roots (all roots for None) except a
    merged one, whose lines count on its target. An archived account that is not merged stays."""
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
    rows = [dict(r) for r in ctx.conn.execute(q).mappings()]
    return [a for a in rows if not is_merged(a)]


def merge_targets(ctx: Ctx) -> dict:
    """Each merged account id to the id of the live account it finally ends on (A into B, then B into C: A
    and B both map to C). The chain is followed by `accounts.merged_ids`, called once for each live account
    that a merged account points at."""
    pointed = set(ctx.conn.execute(select(m.account.c.merged_into_id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.merged_into_id.is_not(None))).scalars())
    if not pointed:
        return {}
    live = set(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(sorted(pointed)),
        m.account.c.merged_into_id.is_(None))).scalars())
    return {source: final for final in sorted(live) for source in merged_ids(ctx, final) if source != final}


def with_merged(ids, targets: dict) -> list:
    """The given ids, then every merged account that ends on one of them: the ids a sum reads before it keys
    each line by `targets`."""
    given = list(ids)
    if not targets:
        return given
    wanted = set(given)
    extra = sorted(src for src, dst in targets.items() if dst in wanted)
    return given + [src for src in extra if src not in wanted]


def merge_line(source: dict, target: dict) -> str:
    """The text line a report adds when the account it was asked for is merged."""
    return f"{source['number']} {source['name']} is merged into {target['number']} {target['name']}."


def resolve_account(ctx: Ctx, said: str) -> tuple[dict, dict | None]:
    """The account named by number or name over every account, merged ones included.

    A merged account resolves to the account it finally ends on; the second
    value is the merged account itself, else None."""
    rows = load_all_accounts(ctx)
    numbered = [a for a in rows if said == a["number"] or masters._norm(said) ==
                masters._norm(f"{a['number']} {a['name']}")]
    picked = numbered[0] if len(numbered) == 1 else masters._match(rows, said, "account")
    if not is_merged(picked):
        return picked, None
    final_id = merge_targets(ctx).get(picked["id"])
    by_id = {a["id"]: a for a in rows}
    final = by_id.get(final_id) if final_id else None
    if final is None or final["id"] == picked["id"]:
        return picked, None
    return final, picked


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
    """Debit and credit sums for the given ids over the dates. Lines of a merged account count on the account
    it ends on, so a merged account's history stays in every total."""
    ids = list(ids)
    if not ids:
        return {}
    targets = merge_targets(ctx)
    read_ids = with_merged(ids, targets)
    le, p = m.ledger_entry, m.posting
    q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit,
                p.c.voucher_type)
         .join(p, p.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids),
                p.c.posting_date >= start, p.c.posting_date <= end))
    out: dict[str, tuple[Decimal, Decimal]] = {aid: (ZERO, ZERO) for aid in ids}
    for row in ctx.conn.execute(q).all():
        if exclude_closing and row.voucher_type == CLOSING:
            continue
        key = targets.get(row.account_id, row.account_id)
        if key not in out:
            continue
        debit, credit = out[key]
        out[key] = (debit + row.functional_debit, credit + row.functional_credit)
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
