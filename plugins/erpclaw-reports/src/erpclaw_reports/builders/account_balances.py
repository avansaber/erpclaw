"""Account balances as of a date, leaves only."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.periods import fiscal_year_bounds, fiscal_year_of

from erpclaw_reports import shared

REPORT_NAME = "account_balances"
TITLE = "Account balances"

ALL_ROOTS = ("asset", "liability", "equity", "income", "expense")
ZERO = Decimal("0")


def _resolve_account(ctx: Ctx, said: str) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)).mappings()]
    numbered = [a for a in rows if said == a["number"] or masters._norm(said) ==
                masters._norm(f"{a['number']} {a['name']}")]
    if len(numbered) == 1:
        return numbered[0]
    return masters._match(rows, said, "account")


def build(ctx: Ctx, inp) -> Result:
    if inp.period is not None:
        shared.resolve_period(ctx, inp)
    as_of, capped = shared.resolve_as_of(ctx, inp)
    asked = inp.as_of
    roots = [inp.root_type] if inp.root_type is not None else list(ALL_ROOTS)
    accounts = shared.load_accounts(ctx, roots)
    by_id = {a["id"]: a for a in accounts}
    leaves = [a for a in accounts if not a["is_group"]]

    co = shared.fy_start_month(ctx)
    fy_start, _ = fiscal_year_bounds(fiscal_year_of(as_of, co), co)
    balance_ids = [a["id"] for a in leaves if a["root_type"] in ("asset", "liability", "equity")]
    pl_ids = [a["id"] for a in leaves if a["root_type"] in ("income", "expense")]
    sums: dict = {}
    if balance_ids:
        sums.update(shared.leaf_sums(ctx, balance_ids, date.min, as_of, exclude_closing=False))
    if pl_ids:
        sums.update(shared.leaf_sums(ctx, pl_ids, fy_start, as_of, exclude_closing=False))
    shared.roll_up(accounts, sums)

    def net_of(aid: str) -> Decimal:
        pair = sums.get(aid)
        if pair is None:
            return ZERO
        if isinstance(pair, (tuple, list)):
            return pair[0] - pair[1]
        return pair

    flipped: dict[str, Decimal] = {a["id"]: shared.flip(a["root_type"], net_of(a["id"])) for a in accounts}
    d = shared.depths(accounts)

    target = None
    if inp.account is not None:
        target = _resolve_account(ctx, inp.account)
        if target["root_type"] not in roots:
            target = None
            picked: list[dict] = []
        elif target["is_group"]:
            picked = [target] if flipped.get(target["id"], ZERO) != 0 else []
        else:
            if target["id"] in by_id:
                picked = [target] if flipped.get(target["id"], ZERO) != 0 else []
            else:
                picked = []
                target = None
    else:
        picked = sorted([a for a in leaves if flipped.get(a["id"], ZERO) != 0],
                        key=lambda a: a["number"])

    if target is not None:
        shown_accounts = picked
        leaf_scope = [target] if not target["is_group"] else [
            a for a in leaves if _within(a, target, by_id)]
    else:
        shown_accounts = picked
        leaf_scope = [a for a in leaves if flipped.get(a["id"], ZERO) != 0] if inp.account is not None else leaves

    if not shown_accounts:
        text = shared.zero_text()
        if capped and asked is not None:
            text = f"{text} Asked {asked:%d %b %Y}, answered as of today {as_of:%d %b %Y}."
        data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
                "debit_total": format(ZERO, "f"), "credit_total": format(ZERO, "f"), "rows": []}
        return Result(text, data)

    debit_total = sum((flipped.get(a["id"], ZERO) for a in leaf_scope if a["normal_side"] == "debit"), ZERO)
    credit_total = sum((flipped.get(a["id"], ZERO) for a in leaf_scope if a["normal_side"] == "credit"), ZERO)

    sh = Shown(ctx.currency)
    debit_shown = sh.amount(debit_total, "total", "debits")
    credit_shown = sh.amount(credit_total, "total", "credits")
    figures = [debit_shown, credit_shown]
    if capped and asked is not None:
        head = (f"Account balances as of {as_of:%d %b %Y} (today; you asked for {asked:%d %b %Y}): "
                f"total debits {debit_shown}, total credits {credit_shown}.")
    else:
        head = (f"Account balances as of {as_of:%d %b %Y}: "
                f"total debits {debit_shown}, total credits {credit_shown}.")
    lines = [head]
    visible = shown_accounts[:8]
    for a in visible:
        balance = flipped.get(a["id"], ZERO)
        shown = sh.amount(balance, "row", f"{a['number']} {a['name']}")
        figures.append(shown)
        side = "Dr" if a["normal_side"] == "debit" else "Cr"
        lines.append(f"  {a['number']} {a['name']}  {shown} {side}")
    tail_line = shared.tail(len(shown_accounts), len(visible))
    if tail_line:
        lines.append(tail_line)

    rows = [{"number": a["number"], "name": a["name"], "indent": d.get(a["id"], 0),
             "side": "Dr" if a["normal_side"] == "debit" else "Cr",
             "balance": format(flipped.get(a["id"], ZERO), "f")} for a in shown_accounts]
    data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
            "debit_total": format(debit_total, "f"), "credit_total": format(credit_total, "f"),
            "rows": rows}
    return Result("\n".join(lines), data, figures, sh.amounts)


def _within(leaf: dict, group: dict, by_id: dict) -> bool:
    current = leaf
    while current.get("parent_id"):
        if current["parent_id"] == group["id"]:
            return True
        current = by_id.get(current["parent_id"], {})
        if not current:
            return False
    return False
