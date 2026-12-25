"""Profit and loss for a period, income less expenses."""
from __future__ import annotations

import calendar
from decimal import Decimal

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.dates import display_day
from erpclaw_core.money import quantize
from erpclaw_core.periods import Period

from erpclaw_reports import cash_basis, shared

REPORT_NAME = "profit_and_loss"
TITLE = "Profit and loss"

ZERO = Decimal("0")

# The cash answer's words.
DEPOSIT_WORDS = "A deposit counts as income on the day an invoice takes it."
AHEAD_LABEL = "Money paid ahead, on no invoice yet"
AHEAD_TAX_WORDS = "Sales tax inside it is not known before an invoice takes it."
NOTES_WORDS = ("The tax of these credit notes stays in \"sales tax\" of the next line, and a credited deposit stays in "
               "\"customer deposits\". The ledger can show 0.00 there: the credit note moved the amount to what you "
               "owe the customer.")
LEFT_OUT_SHOWN = 8  # the largest amounts left out that the words name; the data holds all
NOT_KNOWN_WORDS = ("It is not in this profit. The books do not know if your earlier books were on the cash basis. "
                   "Say it once and the report is right.")
NOT_CASH_WORDS = ("It is not in this profit, because your earlier books were not on the cash basis and counted it "
                  "before.")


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
    view = None
    if basis == "cash":
        view = cash_basis.cash_view(ctx, accounts, period.start, period.end)
        sums = view.sums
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
    if view is not None:
        income_total += view.money_ahead
    expense_total = sum((flipped[a["id"]] for a in leaves if a["root_type"] == "expense"), ZERO)
    profit = income_total - expense_total
    if view is not None:  # the cash answer writes its totals at the currency's scale, also when nothing moved
        income_total, expense_total, profit = (quantize(x, ctx.currency) for x in (income_total, expense_total, profit))
    kept = shared.drop_zero(accounts, flipped)
    told = view is not None and (view.money_ahead or view.left_out or view.money_change or view.difference)
    if not kept and not told:
        data = {"report": REPORT_NAME, "income_total": format(income_total, "f"),
                "expense_total": format(expense_total, "f"), "profit": format(profit, "f"),
                "currency": ctx.currency, "from": period.start.isoformat(),
                "to": period.end.isoformat(), "rows": [], "basis": basis}
        if view is not None:
            data.update(_cash_data(view, ctx.currency))
        return Result(shared.zero_text(), data)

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
    if view is not None:
        figures += _cash_lines(view, sh, lines)
        lines.append(DEPOSIT_WORDS)
    data = {"report": REPORT_NAME, "income_total": format(income_total, "f"),
            "expense_total": format(expense_total, "f"), "profit": format(profit, "f"),
            "currency": ctx.currency, "from": period.start.isoformat(),
            "to": period.end.isoformat(), "rows": rows, "basis": basis}
    if view is not None:
        data.update(_cash_data(view, ctx.currency))
    return Result("\n".join(lines), data, figures, sh.amounts)


def _cash_lines(view: cash_basis.CashView, sh: Shown, lines: list[str]) -> list[str]:
    """The words under the accounts of a cash answer, each figure also in the list of amounts."""
    figures: list[str] = []

    def shown(value, of: str) -> str:
        figures.append(sh.amount(value, "row", of))
        return figures[-1]

    if view.money_ahead:
        lines.append(f"  {AHEAD_LABEL}  {shown(view.money_ahead, AHEAD_LABEL)}")
        if view.taxed:
            lines.append(AHEAD_TAX_WORDS)
        if view.ahead_of_notes > 0:
            lines.append(f"{shown(view.ahead_of_notes, 'money ahead of credit notes')} of it belongs to credit "
                         f"notes and was not given back yet. {NOTES_WORDS}")
    if view.left_out:
        named = "; ".join(f"{x.label} {shown(x.amount, x.label)}" for x in view.left_out[:LEFT_OUT_SHOWN])
        more = view.left_out[LEFT_OUT_SHOWN:]
        if more:
            rest = sum((x.amount for x in more), ZERO)
            named += f"; and {len(more)} more, {shown(rest, 'left out, the rest')} in all"
        lines.append(f"Not in this profit: {named}.")
    lines.append(f"Money in bank, cash, card and clearing accounts changed by "
                 f"{shown(view.money_change, 'change of money')}.")
    if view.difference:
        lines.append(f"{shown(view.difference, 'not explained')} of the change is not explained. Report this.")
    _earlier_words(view, lines, shown)
    return figures


def _old_money(view: cash_basis.CashView) -> tuple:
    """What the report says of old invoices and old bills: with yes, what counts here (without the tax inside them
    and the bills left out); else the money that moved on them."""
    if view.earlier is not None and view.earlier.cash:
        return view.old_invoices_counted, view.old_bills_counted
    return view.old_invoices, view.old_bills


def _earlier_words(view: cash_basis.CashView, lines: list[str], shown) -> None:
    """What the books say about the money that moved on old invoices and old bills in the period, by the answer
    about the earlier books."""
    came, went = _old_money(view)
    if not came and not went:
        return
    answer = view.earlier
    if answer is not None and answer.cash:
        held = []
        if came:
            held.append(f"Old invoices of {shown(came, 'old invoices')}")
        if went:
            held.append(f"{'old bills' if held else 'Old bills'} of {shown(went, 'old bills')}")
        lines.append(f"{' and '.join(held)} count here, by your answer of {display_day(answer.answered_on)}.")
        return
    held = []
    if came:
        held.append(f"{shown(came, 'old invoices')} came in on old invoices")
    if went:
        held.append(f"{shown(went, 'old bills')} went out on old bills")
    lines.append(f"{' and '.join(held)}. {NOT_KNOWN_WORDS if answer is None else NOT_CASH_WORDS}")


def _cash_data(view: cash_basis.CashView, currency: str) -> dict:
    def money(value) -> str:
        return format(quantize(value, currency), "f")

    return {"money_ahead": money(view.money_ahead), "money_change": money(view.money_change),
            "difference": money(view.difference),
            "left_out": [{"number": x.number, "name": x.name, "amount": money(x.amount)} for x in view.left_out],
            "earlier_books": {
                "answer": None if view.earlier is None else ("cash" if view.earlier.cash else "accrual"),
                "answered_on": None if view.earlier is None else view.earlier.answered_on.isoformat(),
                "old_invoices": money(_old_money(view)[0]), "old_bills": money(_old_money(view)[1])}}
