"""Indirect-method cash flow: operations, investing, financing and cash movement."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.ledger import CLOSING
from erpclaw_core.money import quantize

from erpclaw_reports import shared

REPORT_NAME = "cash_flow"
TITLE = "Cash flow"

ZERO = Decimal("0")

UNBALANCED_TEXT = (
    "The cash flow does not tie to the movement on Cash and Bank; "
    "a cash account is missing its type. Nothing was shown."
)

LABELS = [
    "Net profit",
    "Depreciation",
    "Net Change in Accounts Receivable",
    "Net Change in Accounts Payable",
    "Net Change in Inventory",
    "Net Change in Other Balance Sheet Accounts",
    "Net Cash from Operations",
    "Net Change in Fixed Asset",
    "Net Cash from Investing",
    "Net Change in Equity",
    "Net Cash from Financing",
    "Opening cash",
    "Net Change in Cash",
    "Closing cash",
]


def _is_cash(account: dict) -> bool:
    if account.get("account_type") in ("cash", "bank"):
        return True
    return " ".join((account.get("name") or "").split()).lower() == "cash on hand"


def _period_title(period) -> str:
    start, end = period.start, period.end
    if (
        start.year == end.year
        and start.month == end.month
        and start.day == 1
        and end.day == calendar.monthrange(end.year, end.month)[1]
    ):
        return end.strftime("%B %Y")
    return period.label


def _credit_minus_debit(sums: dict, ids: list[str]) -> Decimal:
    total = ZERO
    for aid in ids:
        pair = sums.get(aid)
        if pair is None:
            continue
        debit, credit = pair
        total += credit - debit
    return total


def _debit_minus_credit(sums: dict, ids: list[str]) -> Decimal:
    total = ZERO
    for aid in ids:
        pair = sums.get(aid)
        if pair is None:
            continue
        debit, credit = pair
        total += debit - credit
    return total


def _has_cash_movement(ctx: Ctx, cash_ids: list[str]) -> bool:
    if not cash_ids:
        return False
    read_ids = shared.with_merged(cash_ids, shared.merge_targets(ctx))
    q = (
        select(m.ledger_entry.c.id)
        .where(
            m.ledger_entry.c.company_id == ctx.company_id,
            m.ledger_entry.c.account_id.in_(read_ids),
        )
        .limit(1)
    )
    return ctx.conn.execute(q).first() is not None


def _has_period_entries(ctx: Ctx, start: date, end: date) -> bool:
    le, p = m.ledger_entry, m.posting
    q = (
        select(le.c.id)
        .join(p, p.c.id == le.c.posting_id)
        .where(
            le.c.company_id == ctx.company_id,
            p.c.posting_date >= start,
            p.c.posting_date <= end,
            p.c.voucher_type != CLOSING,
        )
        .limit(1)
    )
    return ctx.conn.execute(q).first() is not None


def build(ctx: Ctx, inp) -> Result:
    period = shared.resolve_period(ctx, inp)
    start, end = period.start, period.end

    accounts = shared.load_accounts(ctx, None)
    leaves = [a for a in accounts if not a["is_group"]]

    depr_ids = [a["id"] for a in leaves if a.get("account_type") == "depreciation"]
    recv_ids = [a["id"] for a in leaves if a.get("account_type") == "receivable"]
    pay_ids = [a["id"] for a in leaves if a.get("account_type") == "payable"]
    stock_ids = [a["id"] for a in leaves if a.get("account_type") == "stock"]
    fixed_ids = [a["id"] for a in leaves if a.get("account_type") == "fixed_asset"]
    equity_ids = [a["id"] for a in leaves if a.get("root_type") == "equity"]
    cash_ids = [a["id"] for a in leaves if _is_cash(a)]

    mapped = set(recv_ids) | set(pay_ids) | set(stock_ids) | set(fixed_ids) | set(equity_ids)
    cash_set = set(cash_ids)
    other_ids = [
        a["id"]
        for a in leaves
        if a.get("root_type") in ("asset", "liability", "equity")
        and a["id"] not in mapped
        and a["id"] not in cash_set
    ]
    other_ids = other_ids + [aid for aid in depr_ids if aid not in other_ids]

    income_ids = [a["id"] for a in leaves if a.get("root_type") == "income"]
    expense_ids = [a["id"] for a in leaves if a.get("root_type") == "expense"]

    pl_ids = income_ids + expense_ids
    pl_sums = shared.leaf_sums(ctx, pl_ids, start, end, exclude_closing=True) if pl_ids else {}
    income_total = ZERO
    for aid in income_ids:
        pair = pl_sums.get(aid)
        if pair is None:
            continue
        debit, credit = pair
        income_total += shared.flip("income", debit - credit)
    expense_total = ZERO
    for aid in expense_ids:
        pair = pl_sums.get(aid)
        if pair is None:
            continue
        debit, credit = pair
        expense_total += shared.flip("expense", debit - credit)
    net_profit = income_total - expense_total

    row_ids = {
        "depr": depr_ids,
        "recv": recv_ids,
        "pay": pay_ids,
        "stock": stock_ids,
        "other": other_ids,
        "fixed": fixed_ids,
        "equity": equity_ids,
    }
    all_row_ids = sorted({aid for ids in row_ids.values() for aid in ids})
    sums = shared.leaf_sums(ctx, all_row_ids, start, end, exclude_closing=True) if all_row_ids else {}

    depr_move = _credit_minus_debit(sums, depr_ids)
    depr_row = -depr_move
    recv_row = _credit_minus_debit(sums, recv_ids)
    pay_row = _credit_minus_debit(sums, pay_ids)
    stock_row = _credit_minus_debit(sums, stock_ids)
    other_row = _credit_minus_debit(sums, other_ids)
    fixed_row = _credit_minus_debit(sums, fixed_ids)
    equity_row = _credit_minus_debit(sums, equity_ids)

    operations = net_profit + depr_row + recv_row + pay_row + stock_row + other_row
    investing = fixed_row
    financing = equity_row
    net_change = operations + investing + financing

    if start > date.min:
        before = shared.leaf_sums(ctx, cash_ids, date.min, start - timedelta(days=1), exclude_closing=False)
        opening = _debit_minus_credit(before, cash_ids)
    else:
        opening = ZERO
    upto = shared.leaf_sums(ctx, cash_ids, date.min, end, exclude_closing=False) if cash_ids else {}
    closing_actual = _debit_minus_credit(upto, cash_ids)
    if net_change != closing_actual - opening:
        raise Refusal(UNBALANCED_TEXT, "cash_flow_unbalanced")
    closing = opening + net_change

    def fmt(value: Decimal) -> str:
        return format(quantize(value, ctx.currency), "f")

    if not _has_cash_movement(ctx, cash_ids) and not _has_period_entries(ctx, start, end):
        data = {
            "report": REPORT_NAME,
            "rows": [],
            "net_change": fmt(ZERO),
            "opening_cash": fmt(ZERO),
            "closing_cash": fmt(ZERO),
            "operations": fmt(ZERO),
            "investing": fmt(ZERO),
            "financing": fmt(ZERO),
            "currency": ctx.currency,
            "from": start.isoformat(),
            "to": end.isoformat(),
        }
        return Result(shared.zero_text(), data)

    values = [
        net_profit,
        depr_row,
        recv_row,
        pay_row,
        stock_row,
        other_row,
        operations,
        fixed_row,
        investing,
        equity_row,
        financing,
        opening,
        net_change,
        closing,
    ]

    sh = Shown(ctx.currency)
    op_s = sh.amount(operations, "total", "operations")
    inv_s = sh.amount(investing, "total", "investing")
    fin_s = sh.amount(financing, "total", "financing")
    nc_s = sh.amount(net_change, "total", "net change")
    close_s = sh.amount(closing, "total", "closing cash")
    figures = [op_s, inv_s, fin_s, nc_s, close_s]
    head = (
        f"Cash flow for {_period_title(period)}: operations {op_s}, "
        f"investing {inv_s}, financing {fin_s}, net change {nc_s}, closing cash {close_s}."
    )
    lines = [head]
    visible = list(zip(LABELS, values))[:8]
    for label, value in visible:
        shown = sh.amount(value, "row", label)
        figures.append(shown)
        lines.append(f"  {label}  {shown}")
    tail_line = shared.tail(len(LABELS), len(visible))
    if tail_line:
        lines.append(tail_line)

    rows = [{"label": label, "name": label, "amount": fmt(value)} for label, value in zip(LABELS, values)]
    data = {
        "report": REPORT_NAME,
        "rows": rows,
        "net_change": fmt(net_change),
        "opening_cash": fmt(opening),
        "closing_cash": fmt(closing),
        "operations": fmt(operations),
        "investing": fmt(investing),
        "financing": fmt(financing),
        "currency": ctx.currency,
        "from": start.isoformat(),
        "to": end.isoformat(),
    }
    return Result("\n".join(lines), data, figures, sh.amounts)
