"""What a pay run owes on each liability account, and how much of it the linked entries have paid; and the answers
that say what a wage payment paid besides a pay run."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.money import canonical, to_decimal

from . import tables as t

ZERO = Decimal(0)
LINKED = "linked"
TAKEN_BACK = "taken_back"


def accounts_of(ctx: Ctx) -> dict[str, dict]:
    return {row["id"]: dict(row) for row in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()}


def live(accounts: dict[str, dict], account_id: str) -> str:
    """The account that counts the lines of this one: itself, or where its merges led."""
    while accounts[account_id]["merged_into_id"] is not None:
        account_id = accounts[account_id]["merged_into_id"]
    return account_id


def is_reversed(ctx: Ctx, posting_id: str) -> bool:
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.reverses_posting_id == posting_id)).first() is not None


def owed_by(ctx: Ctx, accounts: dict[str, dict], run_pk: str) -> dict[str, Decimal]:
    """Per liability account that the run credits more than it debits, the amount, in the order of the run's
    lines."""
    line = t.pay_run_line
    sums: dict[str, Decimal] = {}
    for row in ctx.conn.execute(select(line.c.account_id, line.c.debit, line.c.credit).where(
            line.c.company_id == ctx.company_id, line.c.run_pk == run_pk).order_by(line.c.line_no)):
        account_id = live(accounts, row.account_id)
        sums[account_id] = sums.get(account_id, ZERO) + to_decimal(row.credit) - to_decimal(row.debit)
    return {account_id: value for account_id, value in sums.items()
            if value > 0 and accounts[account_id]["root_type"] == "liability"}


def links(ctx: Ctx, *conditions) -> list[dict]:
    """The standing links that match, each with its run's number and its entry's number and date."""
    link, run, p = t.pay_run_payment, t.pay_run, m.posting
    return [dict(row) for row in ctx.conn.execute(select(
        link, run.c.number.label("run_number"), p.c.voucher_id.label("entry"), p.c.posting_date)
        .join(run, (run.c.company_id == link.c.company_id) & (run.c.id == link.c.run_pk))
        .join(p, (p.c.company_id == link.c.company_id) & (p.c.id == link.c.posting_id))
        .where(link.c.company_id == ctx.company_id, link.c.status == LINKED, *conditions)
        .order_by(run.c.number, p.c.posting_date, p.c.voucher_id, link.c.created_at, link.c.id)).mappings()]


def answers(ctx: Ctx, *conditions) -> list[dict]:
    """The standing answers that match, of the opening balance, wages booked by hand or more than owed, each with
    its entry's number and date and the number of the posting that owed the wages (none for more than owed)."""
    answer, p, owed = t.wage_payment, m.posting, m.posting.alias("owed")
    return [dict(row) for row in ctx.conn.execute(select(
        answer, p.c.voucher_id.label("entry"), p.c.posting_date, owed.c.voucher_id.label("owed_number"))
        .join(p, (p.c.company_id == answer.c.company_id) & (p.c.id == answer.c.posting_id))
        .outerjoin(owed, (owed.c.company_id == answer.c.company_id) & (owed.c.id == answer.c.owed_posting_id))
        .where(answer.c.company_id == ctx.company_id, answer.c.status == LINKED, *conditions)
        .order_by(p.c.posting_date, p.c.voucher_id, answer.c.created_at, answer.c.id)).mappings()]


def of_entry(ctx: Ctx, accounts: dict[str, dict], posting_id: str, account_id: str) -> Decimal:
    """How much of the entry's debit on the account the standing answers of both kinds already name."""
    return (total(links(ctx, t.pay_run_payment.c.posting_id == posting_id), accounts, account_id)
            + total(answers(ctx, t.wage_payment.c.posting_id == posting_id), accounts, account_id))


def owed_on(ctx: Ctx, accounts: dict[str, dict], posting_id: str) -> dict[str, Decimal]:
    """Per account, what a posting (an opening balance, wages booked by hand) credits more than it debits."""
    le = m.ledger_entry
    sums: dict[str, Decimal] = {}
    for row in ctx.conn.execute(select(le.c.account_id, le.c.functional_debit, le.c.functional_credit).where(
            le.c.company_id == ctx.company_id, le.c.posting_id == posting_id).order_by(le.c.line_no)):
        account_id = live(accounts, row.account_id)
        sums[account_id] = sums.get(account_id, ZERO) + to_decimal(row.functional_credit) - to_decimal(
            row.functional_debit)
    return sums


def answered_to(ctx: Ctx, owed_posting_id: str) -> list[dict]:
    """The standing answers that name the posting as the wages they paid, whose entry is not reversed."""
    return [row for row in answers(ctx, t.wage_payment.c.owed_posting_id == owed_posting_id)
            if not is_reversed(ctx, row["posting_id"])]


def paying(ctx: Ctx, run_pk: str) -> list[dict]:
    """The standing links of a run whose entry is not reversed."""
    return [link for link in links(ctx, t.pay_run_payment.c.run_pk == run_pk)
            if not is_reversed(ctx, link["posting_id"])]


def total(rows: list[dict], accounts: dict[str, dict], account_id: str) -> Decimal:
    return sum((to_decimal(r["amount"]) for r in rows if live(accounts, r["account_id"]) == account_id), ZERO)


def _state(paid: Decimal, open_: Decimal) -> str:
    if open_ <= 0:
        return "paid"
    return "part paid" if paid else "open"


def payment_status(ctx: Ctx, accounts: dict[str, dict], run_pk: str) -> dict:
    """Paid, part paid or open: the run as a whole, and each account it owes on. A run that owes on no liability
    account has nothing owed."""
    owed, rows = owed_by(ctx, accounts, run_pk), paying(ctx, run_pk)
    shown = []
    for account_id, value in owed.items():
        paid = total(rows, accounts, account_id)
        account = accounts[account_id]
        shown.append({"account": account["number"], "name": account["name"],
                      "owed": canonical(value, ctx.currency), "paid": canonical(paid, ctx.currency),
                      "open": canonical(value - paid, ctx.currency), "state": _state(paid, value - paid)})
    states = {row["state"] for row in shown}
    whole = states.pop() if len(states) == 1 else ("part paid" if states else "nothing owed")
    return {"paid": whole, "accounts": shown,
            "links": [{"entry": r["entry"], "date": r["posting_date"].isoformat(),
                       "account": accounts[live(accounts, r["account_id"])]["number"],
                       "amount": r["amount"]} for r in rows]}
