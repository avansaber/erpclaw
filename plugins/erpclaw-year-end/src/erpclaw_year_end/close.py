"""`close_year`: close a fiscal year into retained earnings, on an approved card.

The preview runs the shared gates and refuses on the first failure; the
commit resolves the label and calls the engine's `ledger.close_year`, which
re-checks under its locks. The plugin never posts the closing lines itself.
"""
from __future__ import annotations

import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import canonical

from . import gates


class CloseYear(Input):
    year: int = Field(description="The fiscal year label to close, e.g. 2026.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def preview_close(ctx: Ctx, inp: CloseYear) -> Preview:
    state = gates.evaluate(ctx, inp.year)
    if (refused := gates.refusal_for(state, ctx.currency)) is not None:
        raise refused
    assert state.re_account is not None  # refused above otherwise
    re_account = state.re_account
    sh = Shown(ctx.currency)
    sh.line("Year", str(inp.year))
    sh.line("Periods", f"{state.locked} of {len(state.periods)} locked")
    for balance in state.balances:
        side = "Debit" if balance.balance > 0 else "Credit"
        sh.line(f"{balance.number} {balance.name}", f"{side} {sh.amount(abs(balance.balance))}")
    carried = f"{re_account['number']} {re_account['name']}"
    if state.net < 0:
        sh.line("Net", f"Profit {sh.amount(-state.net)} to {carried}")
    elif state.net > 0:
        sh.line("Net", f"Loss {sh.amount(state.net)} to {carried}")
    else:
        sh.line("Net", f"No profit or loss; nothing is carried to {carried}.")
    if not state.stock_item_ids:
        sh.line("Stock", "no stock items")
    else:
        assert state.stock_value is not None and state.inventory_balance is not None
        sh.line("Stock", f"matches ({sh.amount(state.stock_value)} = {sh.amount(state.inventory_balance)})")
    for balance in state.balances:  # the closing lines, in the ledger's own order
        if balance.balance > 0:
            sh.book(f"{balance.number} {balance.name}: credit {sh.amount(balance.balance)}")
        else:
            sh.book(f"{balance.number} {balance.name}: debit {sh.amount(-balance.balance)}")
    if state.net < 0:
        sh.book(f"{carried}: credit {sh.amount(-state.net)}")
    elif state.net > 0:
        sh.book(f"{carried}: debit {sh.amount(state.net)}")
    if not state.balances and state.net == 0:
        sh.book("Nothing is posted: every income and expense balance is zero.")
    sh.warning("Closed years never reopen.")
    sh.title("Close the year")
    token = state_token(inp.year, state.fy["id"], state.fy["status"], re_account["id"], state.chain_bad_seq,
                        state.trial_diff, state.stock_value, state.inventory_balance,
                        *[(p["id"], p["status"]) for p in state.periods],
                        *[(d["id"], d["number"], d["total"]) for d in state.drafts],
                        *[(b.account_id, b.balance) for b in state.balances], state.net)
    # the approval amount: the absolute net carried to retained earnings
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=abs(state.net)))


def read_set_close(ctx: Ctx, inp: CloseYear) -> list[tuple[str, str]]:
    state = gates.evaluate(ctx, inp.year)
    rows: list[tuple[str, str]] = [("company", ctx.company_id), ("fiscal_year", state.fy["id"])]
    rows += [("fiscal_period", p["id"]) for p in state.periods]
    if state.re_account is not None:
        rows.append(("account", state.re_account["id"]))
    rows += [("sales_invoice", d["id"]) for d in state.drafts]
    rows += state.stock_read_set
    return rows


def _close_result(ctx: Ctx, label: int) -> Result:
    """The committed close from the stored rows: the commit and the
    operation-key read-back say the same."""
    fy = gates.load_year(ctx, label)
    close = ctx.conn.execute(select(m.fiscal_year_close).where(
        m.fiscal_year_close.c.fiscal_year_id == fy["id"])).mappings().first()
    if close is None:
        raise Refusal(gates.NO_YEAR, "no_year")
    re_account = ledger.account_by_type(ctx, "retained_earnings")
    carried = f"{re_account['number']} {re_account['name']}"
    profit = Decimal("0")  # profit-positive: the credit the net carried, or its debit as a loss
    if close["closing_posting_id"] is not None:
        le = m.ledger_entry  # books money, as the close posted it
        for row in ctx.conn.execute(select(le.c.account_id, le.c.functional_debit, le.c.functional_credit).where(
                le.c.posting_id == close["closing_posting_id"]).order_by(le.c.line_no)).mappings():
            if row["account_id"] == re_account["id"]:
                profit += row["functional_credit"] - row["functional_debit"]
    sh = Shown(ctx.currency)
    net = canonical(profit, ctx.currency)  # the books' own spelling: "0.00" on USD books, "0" on JPY books
    if profit == 0:
        return Result(f"Closed fiscal year {label}. No profit or loss; nothing was carried to {carried}.",
                      {"year": label, "net": net})
    shown = sh.amount(abs(profit), "value", str(label))
    side = "Profit" if profit > 0 else "Loss"
    return Result(f"Closed fiscal year {label}. {side} {shown} {ctx.currency} carried to {carried}.",
                  {"year": label, "net": net}, [shown], sh.amounts)


def commit_close(ctx: Ctx, inp: CloseYear, key: str) -> Result:
    fy = gates.load_year(ctx, inp.year)
    ledger.close_year(ctx, fy["id"])
    return _close_result(ctx, inp.year)


def close_by_key(ctx: Ctx, key: str) -> Result | None:
    outcome = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id)).mappings().first()
    if outcome is None or outcome["status"] != "committed":
        return None
    card = ctx.conn.execute(select(m.approval).where(
        m.approval.c.id == outcome["approval_id"])).mappings().first()
    if card is None or card["contract"] != "close_year":
        return None
    try:
        return _close_result(ctx, json.loads(card["args_json"])["year"])
    except Refusal:
        return None


CONTRACT = WriteContract(
    "close_year", "year_end", "write",
    "Close a fiscal year, carrying its profit or loss to retained earnings.",
    CloseYear, preview=preview_close, commit=commit_close, find_by_operation_key=close_by_key,
    read_set=read_set_close, amounts=("value",), moves_money=True, policy_class="ask",
    no_date_reason={"en": "Closing the year posts on the last day of that year."})
