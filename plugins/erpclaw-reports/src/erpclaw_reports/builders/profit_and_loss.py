"""Profit and loss for a period, income less expenses."""
from __future__ import annotations

import calendar
from decimal import Decimal

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.periods import Period

from erpclaw_reports import cash_basis, shared

REPORT_NAME = "profit_and_loss"
TITLE = "Profit and loss"

ZERO = Decimal("0")

# The cash answer's words: a final invoice that nets deposits counts by the share paid of its netted total.
DEPOSIT_WORDS = ("On a cash basis a final invoice that nets deposits counts the deposit money only as the final "
                 "is paid: a deposit invoice has no income line.")
OPENING_NOTE = ("A payment in this period was on an invoice or bill brought in from earlier books, so it adds "
                "nothing here: its income or cost was in the earlier books.")


def _label(period: Period) -> str:
    start, end = period.start, period.end
    if (start.year == end.year and start.month == end.month and start.day == 1
            and end.day == calendar.monthrange(start.year, start.month)[1]):
        return start.strftime("%B %Y")
    return period.label


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    accounts = shared.load_accounts(ctx, ["income", "expense"])
    leaves = [a for a in accounts if not a["is_group"]]
    ids = [a["id"] for a in leaves]
    basis = getattr(inp, "basis", "accrual")
    opening_paid = False
    if basis == "cash":
        found = cash_basis.cash_sums(ctx, accounts, period.start, period.end)
        sums, opening_paid = found.sums, found.opening_paid
    else:
        sums = shared.leaf_sums(ctx, ids, period.start, period.end, exclude_closing=True)
    shared.roll_up(accounts, sums)

    def net_of(aid: str) -> Decimal:
        pair = sums.get(aid)
        if pair is None:
            return ZERO
        if isinstance(pair, (tuple, list)):
            return pair[0] - pair[1]
        return pair

    flipped: dict[str, Decimal] = {
        a["id"]: shared.flip(a["root_type"], net_of(a["id"])) for a in accounts
    }
    income_total = sum((flipped[a["id"]] for a in leaves if a["root_type"] == "income"), ZERO)
    expense_total = sum((flipped[a["id"]] for a in leaves if a["root_type"] == "expense"), ZERO)
    profit = income_total - expense_total
    kept = shared.drop_zero(accounts, flipped)
    if not kept:
        data = {"report": REPORT_NAME, "income_total": format(income_total, "f"),
                "expense_total": format(expense_total, "f"), "profit": format(profit, "f"),
                "currency": ctx.currency, "from": period.start.isoformat(),
                "to": period.end.isoformat(), "rows": [], "basis": basis}
        text = shared.zero_text()
        if basis == "cash" and opening_paid:
            text = f"{text}\n{OPENING_NOTE}"
        return Result(text, data)

    d = shared.depths(accounts)
    by_id = {a["id"]: a for a in accounts}

    def parent_number(account: dict) -> str | None:
        pid = account.get("parent_id")
        if not pid:
            return None
        parent = by_id.get(pid)
        return parent["number"] if parent else None

    rows = [{"number": a["number"], "name": a["name"], "indent": d.get(a["id"], 0),
             "parent": parent_number(a), "amount": format(flipped[a["id"]], "f")} for a in kept]
    text_accounts = [a for a in kept if not a["is_group"]]
    visible = text_accounts[:8]
    sh = Shown(ctx.currency)
    profit_shown = sh.amount(profit, "total", "profit")
    income_shown = sh.amount(income_total, "total", "income")
    expense_shown = sh.amount(expense_total, "total", "expense")
    figures = [profit_shown, income_shown, expense_shown]
    on = " on a cash basis" if basis == "cash" else ""
    head = (f"Profit for {_label(period)}{on} is {profit_shown}: "
            f"income {income_shown}, expense {expense_shown}.")
    lines = [head]
    for a in visible:
        shown = sh.amount(flipped[a["id"]], "row", f"{a['number']} {a['name']}")
        figures.append(shown)
        lines.append(f"  {a['number']} {a['name']}  {shown}")
    tail_line = shared.tail(len(text_accounts), len(visible))
    if tail_line:
        lines.append(tail_line)
    if basis == "cash":
        if opening_paid:
            lines.append(OPENING_NOTE)
        lines.append(DEPOSIT_WORDS)
    data = {"report": REPORT_NAME, "income_total": format(income_total, "f"),
            "expense_total": format(expense_total, "f"), "profit": format(profit, "f"),
            "currency": ctx.currency, "from": period.start.isoformat(),
            "to": period.end.isoformat(), "rows": rows, "basis": basis}
    return Result("\n".join(lines), data, figures, sh.amounts)
