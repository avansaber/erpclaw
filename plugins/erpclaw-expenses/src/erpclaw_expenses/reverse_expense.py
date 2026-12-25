"""Undo an expense by its number: the exact mirror of its posting.

The expense row is found by its number, then its `supplier_expense` posting by the row's id. The mirror swaps
every debit and credit (an expense of 120.00, debit 6100 and credit 1100, is undone by debit 1100 and credit
6100), dated today unless the owner said a date, never before the expense; the ledger refuses a second undo.
The expense row is insert-only, so the undo is the reversal posting itself.

While a move journal has taken a line of the expense to another account, the undo is refused, naming that
journal: the mirror would put the line back on its old account while the moved amount stays on the new one, so
the old account would go below zero by it.

An expense paired with a bank line leaves that line in the same commit when the month is open: the line is open
again with its rest. A closed statement stays closed, and the undo waits on the list of the next card.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import call_service, manifest_of

from . import tables as t

NAME = "reverse_expense"
CALLER = "expenses"
VOUCHER = "supplier_expense"
BANK_WORDS = ("If a bank line is paired with it: in an open month that line is open again. A closed statement "
              "stays closed, and this undo waits on the list.")


class ReverseExpense(Input):
    expense: str = Field(min_length=1, max_length=30,
                         description="The expense number the owner named, e.g. EXP-2026-00001.")
    date: dt.date | None = Field(default=None, description="The reversal date, only if the owner said one (ISO).")


@dataclass
class UndoPlan:
    expense: dict
    original: dict
    mirror: list[ledger.Line]
    when: dt.date
    accounts: dict[str, dict]


def _reversal_of(ctx: Ctx, voucher_type: str, voucher_id: str) -> str | None:
    """The id of the reversal of the voucher's posting, or None while it stands."""
    p = m.posting
    original = ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
        p.c.voucher_id == voucher_id)).scalar()
    return None if original is None else ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.reverses_posting_id == original)).scalar()


def _check_moves(ctx: Ctx, label: str, posting_id: str) -> None:
    """Refuse while a move journal that still stands took a line of the posting to another account."""
    try:
        moved = call_service(ctx, CALLER, "transactions.move_journals", {"posting_id": posting_id})["journals"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    standing = [n for n in moved if _reversal_of(ctx, "journal", n) is None]
    if standing:
        raise Refusal(f"A line of {label} was moved to another account by journal {', '.join(standing)}. Reverse "
                      f"{standing[0]} first, then undo {label}.", "moved_by_journal", options=standing)


def _plan(ctx: Ctx, inp: ReverseExpense) -> UndoPlan:
    number = inp.expense.strip().upper()
    row = ctx.conn.execute(select(t.expense).where(
        t.expense.c.company_id == ctx.company_id, t.expense.c.number == number)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find expense '{inp.expense}'.", "expense_unknown", field="expense")
    expense = dict(row)
    when = inp.date or ctx.today
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date", field="date")
    original = ledger.posting_for_voucher(ctx, VOUCHER, expense["id"])
    if _reversal_of(ctx, VOUCHER, expense["id"]) is not None:
        raise Refusal(f"{number} is already reversed.", "already_reversed")
    _check_moves(ctx, number, original["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    ids = sorted({ln.account_id for ln in mirror})
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids))).mappings()}
    return UndoPlan(expense, original, mirror, when, accounts)


def preview_reverse_expense(ctx: Ctx, inp: ReverseExpense) -> Preview:
    plan = _plan(ctx, inp)
    exp = plan.expense
    sh = Shown(ctx.currency)
    sh.title("Undo an expense")
    sh.line("Expense", exp["number"])
    sh.line("Amount", f"{sh.amount(to_decimal(exp['amount']))} {exp['currency']}")
    sh.line("Dated", f"{exp['spent_on']:%d %b %Y}")
    if exp["note"]:
        sh.line("Note", exp["note"])
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    if manifest_of("bank") is not None:
        sh.line("Bank line", BANK_WORDS)
    for ln in plan.mirror:
        acc = plan.accounts[ln.account_id]
        side, value = ("debit", ln.debit) if ln.debit > 0 else ("credit", ln.credit)
        sh.book(f"{acc['number']} {acc['name']}: {side} {sh.amount(value)} {ln.currency or ctx.currency}")
    sh.book(f"The original entries stay; reversing entries are added on {plan.when:%d %b %Y}.")
    lines = json.dumps([[ln.account_id, str(ln.debit), str(ln.credit)] for ln in plan.mirror])
    # the approval amount: the reversed expense's total in the books currency
    books = sum((ln.functional_debit if ln.functional_debit is not None else ln.debit
                 for ln in plan.mirror), ledger.ZERO)
    return Preview(sh.card(), state_token(NAME, plan.original["id"], plan.when, lines),
                   needs=ApprovalNeeds(amount=books))


def read_set_reverse_expense(ctx: Ctx, inp: ReverseExpense) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return ([("company", ctx.company_id), ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
             (t.expense.name, plan.expense["id"]), ("posting", plan.original["id"])]
            + [("account", a) for a in sorted(plan.accounts)])


def _unlink_bank_line(ctx: Ctx, expense: dict) -> None:
    """The reversed expense leaves every bank line link, in the approved commit. A host without the bank plugin
    skips this (no bank links); books with the bank plugin off have none to remove."""
    from erpclaw_core.approvals import committing

    if manifest_of("bank") is None or committing(ctx) is None:
        return
    try:
        call_service(ctx, CALLER, "bank.unlink_voucher",
                     {"voucher_type": VOUCHER, "voucher_id": expense["id"], "number": expense["number"]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def _result(ctx: Ctx, number: str, amount, when: dt.date) -> Result:
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(amount, 'amount', number)} {ctx.currency}"
    return Result(f"Undid expense {number} ({shown}), reversed on {when:%d %b %Y}; the original entries are kept.",
                  {"number": number, "amount": format(amount, "f")}, [shown], sh.amounts)


def commit_reverse_expense(ctx: Ctx, inp: ReverseExpense, key: str) -> Result:
    plan = _plan(ctx, inp)
    exp = plan.expense
    ledger.lock_chain(ctx)
    posted = ledger.reverse(ctx, plan.original["id"], plan.when)
    _unlink_bank_line(ctx, exp)
    amount = to_decimal(exp["amount"])
    audit(ctx, NAME, t.expense.name, exp["id"],
          detail={"number": exp["number"], "amount": format(amount, "f"), "posting_id": posted.posting_id})
    return _result(ctx, exp["number"], amount, plan.when)


def reverse_expense_by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed undo by its operation key, from its outcome row (the reversal posting carries no key)."""
    o = m.operation_outcome
    row = ctx.conn.execute(select(o.c.result_json).where(
        o.c.key == key, o.c.company_id == ctx.company_id, o.c.status == "committed")).scalar()
    if row is None:
        return None
    r = json.loads(row)
    return Result(r.get("text") or "", r.get("data") or {})


CONTRACT = WriteContract(
    NAME, CALLER, "write",
    "Undo an expense by its number: the exact mirror of its posting, dated today unless the owner said a date.",
    ReverseExpense, preview=preview_reverse_expense, commit=commit_reverse_expense,
    find_by_operation_key=reverse_expense_by_key, read_set=read_set_reverse_expense,
    amounts=("amount",), moves_money=True, policy_class="ask")
