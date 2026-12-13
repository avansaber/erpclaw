"""Trial balance for a period: opening, movement and closing per account."""
from __future__ import annotations

import calendar
from decimal import Decimal

from sqlalchemy import or_, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.ledger import CLOSING, OPENING
from erpclaw_core.money import fmt, quantize
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of

from erpclaw_reports import shared

REPORT_NAME = "trial_balance"
TITLE = "Trial balance"

ZERO = Decimal("0")
BALANCE_ROOTS = ("asset", "liability", "equity")
PL_ROOTS = ("income", "expense")


def _period_name(period: Period) -> str:
    start, end = period.start, period.end
    if start.day == 1 and start.year == end.year and start.month == end.month:
        last = calendar.monthrange(start.year, start.month)[1]
        if end.day == last:
            return start.strftime("%B %Y")
    return period.label


def _opening_sums(ctx: Ctx, ids: list[str], from_date, fy_start=None) -> dict:
    out: dict[str, tuple[Decimal, Decimal]] = {aid: (ZERO, ZERO) for aid in ids}
    if not ids:
        return out
    targets = shared.merge_targets(ctx)
    read_ids = shared.with_merged(ids, targets)
    le, p = m.ledger_entry, m.posting
    cond = or_(p.c.posting_date < from_date, p.c.voucher_type == OPENING)
    q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit)
         .join(p, p.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids), cond))
    if fy_start is not None:
        q = q.where(p.c.posting_date >= fy_start)
    for row in ctx.conn.execute(q).all():
        key = targets.get(row.account_id, row.account_id)
        if key not in out:
            continue
        debit, credit = out[key]
        out[key] = (debit + row.functional_debit, credit + row.functional_credit)
    return out


def _period_sums(ctx: Ctx, ids: list[str], from_date, to_date) -> dict:
    out: dict[str, tuple[Decimal, Decimal]] = {aid: (ZERO, ZERO) for aid in ids}
    if not ids:
        return out
    targets = shared.merge_targets(ctx)
    read_ids = shared.with_merged(ids, targets)
    le, p = m.ledger_entry, m.posting
    q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit)
         .join(p, p.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids),
                p.c.posting_date >= from_date, p.c.posting_date <= to_date,
                p.c.voucher_type.notin_([OPENING, CLOSING])))
    for row in ctx.conn.execute(q).all():
        key = targets.get(row.account_id, row.account_id)
        if key not in out:
            continue
        debit, credit = out[key]
        out[key] = (debit + row.functional_debit, credit + row.functional_credit)
    return out


def _unclosed(ctx: Ctx, pl_ids: list[str], fy_start) -> tuple[Decimal, list[int]]:
    """Income less expense dated before this fiscal year, and the earlier years not closed.

    A close zeroes every income and expense balance up to its year's end (`core/ledger.py` `close_year`, years
    close in order), and its closing posting counts here, so a closed year adds nothing: what is left is the profit
    (a loss below zero) of the earlier years not closed. The year cut keeps it out of the income and expense
    openings while its other side stays in the balance-sheet openings, so on balanced books it is exactly closing
    debits less closing credits."""
    profit = ZERO
    if pl_ids:
        read_ids = shared.with_merged(pl_ids, shared.merge_targets(ctx))
        le, p = m.ledger_entry, m.posting
        for row in ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit)
                                    .join(p, p.c.id == le.c.posting_id)
                                    .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(read_ids),
                                           p.c.posting_date < fy_start)).all():
            profit += row.functional_credit - row.functional_debit
    fy = m.fiscal_year
    labels = list(ctx.conn.execute(select(fy.c.label).where(
        fy.c.company_id == ctx.company_id, fy.c.status != "closed", fy.c.start_date < fy_start)
        .order_by(fy.c.start_date)).scalars())
    return profit, labels


def _unclosed_line(sh: Shown, profit: Decimal, labels: list[int]) -> tuple[str, str]:
    """The one line that says the earlier years are not closed and that their profit or loss is the difference,
    with the figure it shows."""
    side = "profit" if profit > 0 else "loss"
    shown = sh.amount(abs(profit), "total", f"unclosed {side}")
    if len(labels) == 1:
        years, its = f"Fiscal year {labels[0]} is", "its"
    else:
        years, its = f"Fiscal years {', '.join(map(str, labels[:-1]))} and {labels[-1]} are", "their"
    more, less = ("debits", "credits") if profit > 0 else ("credits", "debits")
    return (f"{years} not closed: {its} {side} of {shown} is not in the income and expense openings, "
            f"which is why closing {more} exceed closing {less}."), shown


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    accounts = shared.load_accounts(ctx, None)
    by_id = {a["id"]: a for a in accounts}
    id_to_number = {a["id"]: a["number"] for a in accounts}
    leaves = [a for a in accounts if not a["is_group"]]

    co = shared.fy_start_month(ctx)
    fy_start, _ = fiscal_year_bounds(fiscal_year_of(period.start, co), co)

    balance_ids = [a["id"] for a in leaves if a["root_type"] in BALANCE_ROOTS]
    pl_ids = [a["id"] for a in leaves if a["root_type"] in PL_ROOTS]
    opening: dict = {}
    opening.update(_opening_sums(ctx, balance_ids, period.start))
    opening.update(_opening_sums(ctx, pl_ids, period.start, fy_start))
    leaf_ids = [a["id"] for a in leaves]
    movement = _period_sums(ctx, leaf_ids, period.start, period.end)

    shared.roll_up(accounts, opening)
    shared.roll_up(accounts, movement)

    def pair(d: dict, aid: str) -> tuple[Decimal, Decimal]:
        v = d.get(aid, (ZERO, ZERO))
        if isinstance(v, (tuple, list)):
            return (v[0], v[1])
        return (v, ZERO) if v >= 0 else (ZERO, -v)

    values: dict[str, tuple] = {}
    for a in accounts:
        aid = a["id"]
        od, oc = pair(opening, aid)
        pd, pc = pair(movement, aid)
        values[aid] = (od, oc, pd, pc, od + pd, oc + pc)

    kept = shared.drop_zero(accounts, values)

    closing_debit = ZERO
    closing_credit = ZERO
    for a in leaves:
        od, oc, pd, pc, cd, cc = values[a["id"]]
        closing_debit += cd
        closing_credit += cc
    balanced = closing_debit == closing_credit
    unclosed, open_years = (ZERO, []) if balanced else _unclosed(ctx, pl_ids, fy_start)
    # on balanced books only an earlier year not closed makes the two sides differ, and by exactly its profit
    if not balanced and (closing_debit - closing_credit != unclosed or not open_years):
        d_shown = fmt(closing_debit, ctx.currency)
        c_shown = fmt(closing_credit, ctx.currency)
        raise Refusal(
            f"Closing debits {d_shown} do not equal closing credits {c_shown}. Nothing was shown.",
            "trial_balance_off")

    data_base = {"report": REPORT_NAME, "balanced": balanced, "currency": ctx.currency,
                 "from": period.start.isoformat(), "to": period.end.isoformat()}
    if not kept:
        return Result(shared.zero_text(), {**data_base, "rows": []})

    d = shared.depths(accounts)
    rows = []
    for a in kept:
        od, oc, pd, pc, cd, cc = values[a["id"]]
        pid = a.get("parent_id")
        parent = id_to_number.get(pid) if pid and pid in by_id else None
        rows.append({"number": a["number"], "name": a["name"], "indent": d.get(a["id"], 0),
                     "parent": parent, "opening_debit": format(quantize(od, ctx.currency), "f"),
                     "opening_credit": format(quantize(oc, ctx.currency), "f"),
                     "debit": format(quantize(pd, ctx.currency), "f"),
                     "credit": format(quantize(pc, ctx.currency), "f"),
                     "closing_debit": format(quantize(cd, ctx.currency), "f"),
                     "closing_credit": format(quantize(cc, ctx.currency), "f")})

    sh = Shown(ctx.currency)
    if balanced:
        total_shown = sh.amount(closing_debit, "total", "closing")
        figures = [total_shown]
        lines = [f"Trial balance for {_period_name(period)} balances at {total_shown}."]
    else:
        d_shown = sh.amount(closing_debit, "total", "closing debits")
        c_shown = sh.amount(closing_credit, "total", "closing credits")
        line, u_shown = _unclosed_line(sh, unclosed, open_years)
        lines = [f"Trial balance for {_period_name(period)}: closing debits {d_shown}, closing credits {c_shown}.",
                 line]
        figures = [d_shown, c_shown, u_shown]
    with_movement = [a for a in kept if values[a["id"]][2] != 0 or values[a["id"]][3] != 0]
    visible = with_movement[:8]
    for a in visible:
        _od, _oc, _pd, _pc, cd, cc = values[a["id"]]
        label = f"{a['number']} {a['name']}"
        if cd != 0 and cc == 0:
            shown = sh.amount(cd, "row", label)
            figures.append(shown)
            lines.append(f"  {label}  {shown} Dr")
        elif cc != 0 and cd == 0:
            shown = sh.amount(cc, "row", label)
            figures.append(shown)
            lines.append(f"  {label}  {shown} Cr")
        else:
            d_shown = sh.amount(cd, "row", label)
            c_shown = sh.amount(cc, "row", label)
            figures.append(d_shown)
            figures.append(c_shown)
            lines.append(f"  {label}  Dr {d_shown} Cr {c_shown}")
    tail_line = shared.tail(len(with_movement), len(visible))
    if tail_line:
        lines.append(tail_line)

    return Result("\n".join(lines), {**data_base, "rows": rows}, figures, sh.amounts)
