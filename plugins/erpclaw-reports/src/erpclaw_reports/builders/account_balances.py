"""Account balances as of a date, leaves only."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.periods import fiscal_year_bounds, fiscal_year_of

from erpclaw_reports import shared

REPORT_NAME = "account_balances"
TITLE = "Account balances"

ALL_ROOTS = ("asset", "liability", "equity", "income", "expense")
ZERO = Decimal("0")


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

    # the sign comes from the account's own normal side: a credit-side asset (wear) and a debit-side equity
    # account (dividends) show as a positive balance on their own side, like every other account
    flipped: dict[str, Decimal] = {
        a["id"]: net_of(a["id"]) if a["normal_side"] == "debit" else -net_of(a["id"]) for a in accounts}
    d = shared.depths(accounts)

    target = None
    merged_source = None
    if inp.account is not None:
        target, merged_source = shared.resolve_account(ctx, inp.account)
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

    merge_text = ""
    if merged_source is not None and target is not None and target["id"] != merged_source["id"]:
        merge_text = shared.merge_line(merged_source, target)

    if target is not None:
        shown_accounts = picked
        leaf_scope = [target] if not target["is_group"] else [
            a for a in leaves if _within(a, target, by_id)]
    else:
        shown_accounts = picked
        leaf_scope = [a for a in leaves if flipped.get(a["id"], ZERO) != 0] if inp.account is not None else leaves

    if not shown_accounts:
        text = shared.zero_text()
        if merge_text:
            text = f"{text} {merge_text}"
        if capped and asked is not None:
            text = f"{text} Asked {asked:%d %b %Y}, answered as of today {as_of:%d %b %Y}."
        data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
                "debit_total": format(ZERO, "f"), "credit_total": format(ZERO, "f"),
                "unclosed_profit": format(ZERO, "f"), "rows": []}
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
    unclosed = ZERO
    if inp.account is None and inp.root_type is None:
        profit, open_years = shared.unclosed(ctx, pl_ids, fy_start)
        # only an earlier year not closed makes the two totals differ on balanced books, and by exactly its profit
        if open_years and profit != 0 and debit_total - credit_total == profit:
            unclosed = profit
            side = "profit" if profit > 0 else "loss"
            shown = sh.amount(abs(profit), "total", f"unclosed {side}")
            figures.append(shown)
            years, its = shared.years_not_closed(open_years)
            more, less = ("debits", "credits") if profit > 0 else ("credits", "debits")
            lines.append(f"{years} not closed: {its} {side} of {shown} is not in the income and expense "
                         f"balances, which is why total {more} exceed total {less}.")
    visible = shown_accounts[:8]
    for a in visible:
        balance = flipped.get(a["id"], ZERO)
        shown = sh.amount(balance, "row", f"{a['number']} {a['name']}")
        figures.append(shown)
        side = "Dr" if a["normal_side"] == "debit" else "Cr"
        lines.append(f"  {a['number']} {a['name']}  {shown} {side}")
    if merge_text:
        lines.append(merge_text)
    tail_line = shared.tail(len(shown_accounts), len(visible))
    if tail_line:
        lines.append(tail_line)

    rows = [{"number": a["number"], "name": a["name"], "indent": d.get(a["id"], 0),
             "side": "Dr" if a["normal_side"] == "debit" else "Cr",
             "balance": format(flipped.get(a["id"], ZERO), "f")} for a in shown_accounts]
    data = {"report": REPORT_NAME, "as_of": as_of.isoformat(), "currency": ctx.currency,
            "debit_total": format(debit_total, "f"), "credit_total": format(credit_total, "f"),
            "unclosed_profit": format(unclosed, "f"), "rows": rows}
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
