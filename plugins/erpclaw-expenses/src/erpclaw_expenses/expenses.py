"""Record a spend that is already paid, under one expense account.

One action, `record_expense`: the posting is a paid-now pair of lines (debit
the expense account, credit the bank or cash account), with no party on
either line and no payable row.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select

from erpclaw_core import accounts, dimensions, ledger, payables
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown
from erpclaw_core.money import PLAIN, MoneyError, to_amount, to_decimal
from erpclaw_core.numbering import next_number

from . import tables as t

NAME = "record_expense"
VOUCHER = "supplier_expense"
SPECIAL_LEAVES = ("6810", "6820", "6900")


def _plain_amount(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The amount must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The amount must be an exact plain number.")
    return value


class RecordExpenseInput(Input):
    amount: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] = Field(
        description="The amount paid as exact decimal text, e.g. 45.00.")
    account: str = Field(
        max_length=200, description="The expense account, by number or name, exactly as the owner said it.")
    paid_from: str | None = Field(
        default=None, max_length=200,
        description="The bank or cash account it was paid from, only if the owner named one.")
    date: dt.date | None = Field(
        default=None, description="The date paid, only if the owner said one.")
    note: str | None = Field(
        default=None, max_length=500, description="What it was for, in the owner's words.")
    dimensions: dict[str, str] | None = Field(
        default=None, description="The tags for this expense, kind name to value name, at most 5.")


@dataclass
class ExpensePlan:
    amount: Decimal
    expense: dict
    paid_from: dict
    spent_on: dt.date
    period: dict
    note: str | None
    defaulted: bool
    tags: dict | None = None  # the expense's tags, kind name to value row


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _amount(ctx: Ctx, value) -> Decimal:
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"The amount must be a plain amount in {ctx.currency}: {exc}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount must be more than zero.", "bad_amount")
    return amount


def _expense_account(ctx: Ctx, said: str) -> dict:
    row = accounts.find_account(ctx, said)
    if row["is_group"] or row["frozen"] or row["root_type"] != "expense" or row["number"] in SPECIAL_LEAVES:
        raise Refusal(f"{row['number']} {row['name']} is not a usable expense account.", "account_not_expense",
                      field="account")
    return row


def _plan(ctx: Ctx, inp: RecordExpenseInput) -> ExpensePlan:
    amount = _amount(ctx, inp.amount)
    expense = _expense_account(ctx, inp.account)
    paid_from = payables.paying_account(ctx, inp.paid_from, field="paid_from")
    defaulted = not inp.paid_from
    spent_on = inp.date or ctx.today
    if spent_on > ctx.today:
        raise Refusal("An expense can't be dated in the future.", "future_date")
    try:
        tags = dimensions.validate(ctx, inp.dimensions)
    except Refusal as refusal:
        refusal.data["field"] = "dimensions"
        raise
    mapping = {name: row["name"] for name, row in tags.items()} or None
    period = dict(ledger.open_period(ctx, spent_on))
    lines = [ledger.Line(expense["id"], debit=amount, dimensions=mapping),
             ledger.Line(paid_from["id"], credit=amount)]
    ledger.check_post(ctx, spent_on, VOUCHER, None, lines)
    return ExpensePlan(amount, expense, paid_from, spent_on, period, inp.note or None, defaulted, tags)


def preview_expense(ctx: Ctx, inp: RecordExpenseInput) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record an expense")
    sh.line("Amount", f"{sh.amount(plan.amount)} {ctx.currency}")
    sh.line("Expense account", f"{plan.expense['number']} {plan.expense['name']}")
    sh.line("Paid from", f"{plan.paid_from['number']} {plan.paid_from['name']}")
    sh.line("Date", f"{plan.spent_on:%d %b %Y}")
    if plan.note:
        sh.line("Note", plan.note)
    if plan.tags:
        sh.line("Tags", dimensions.card_tags({name: row["name"] for name, row in plan.tags.items()}))
    sh.line("Supplier", "No supplier owes anything: this was paid at once.")
    expense_row = f"{plan.expense['name']} +{sh.amount(plan.amount)}"
    if plan.tags:
        expense_row += f"; tags {dimensions.card_tags({name: row['name'] for name, row in plan.tags.items()})}"
    sh.book(expense_row)
    sh.book(f"{plan.paid_from['name']} -{sh.amount(plan.amount)}")
    if plan.defaulted:
        label = f"{plan.paid_from['number']} {plan.paid_from['name']}"
        sh.filled("paid_from", label, "only_one",
                  f"{label}: you did not name an account, and it is the only bank account.")
    parts: list = [plan.amount, plan.expense["id"], plan.paid_from["id"], plan.spent_on, plan.note or ""]
    parts += [f"{name}={row['id']}" for name, row in sorted((plan.tags or {}).items())]
    return Preview(sh.card(), _token(*parts))


def read_set_expense(ctx: Ctx, inp: RecordExpenseInput) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("fiscal_period", plan.period["id"]),
            ("account", plan.expense["id"]), ("account", plan.paid_from["id"]),
            *[("dimension_value", row["id"]) for row in (plan.tags or {}).values()]]


def _expense_result(ctx: Ctx, exp: dict) -> Result:
    expense_acct = dict(ctx.conn.execute(select(m.account).where(
        m.account.c.id == exp["account_id"])).mappings().one())
    paid_from_acct = dict(ctx.conn.execute(select(m.account).where(
        m.account.c.id == exp["paid_from_id"])).mappings().one())
    amount = to_decimal(exp["amount"])
    sh = Shown(ctx.currency)
    shown = sh.amount(amount, "amount", exp["number"])
    text = (f"Recorded expense {exp['number']}: {shown} {ctx.currency} for {expense_acct['name']}, "
            f"paid from {paid_from_acct['name']} on {exp['spent_on']:%d %b %Y}.")
    return Result(text, {"number": exp["number"], "amount": format(amount, "f")}, [shown], sh.amounts)


def commit_expense(ctx: Ctx, inp: RecordExpenseInput, key: str) -> Result:
    plan = _plan(ctx, inp)
    voucher_id = new_id()
    number = next_number(ctx, "EXP", plan.spent_on)
    ctx.conn.execute(t.expense.insert().values(
        id=voucher_id, company_id=ctx.company_id, number=number, spent_on=plan.spent_on,
        account_id=plan.expense["id"], amount=plan.amount, paid_from_id=plan.paid_from["id"],
        note=plan.note, currency=ctx.currency, operation_key=key, created_at=now(),
        dimension_set_id=dimensions.set_for(ctx, inp.dimensions)))
    mapping = {name: row["name"] for name, row in (plan.tags or {}).items()} or None
    lines = [ledger.Line(plan.expense["id"], debit=plan.amount, dimensions=mapping),
             ledger.Line(plan.paid_from["id"], credit=plan.amount)]
    posted = ledger.post(ctx, plan.spent_on, VOUCHER, voucher_id, lines, operation_key=key)
    audit(ctx, "record_expense", "purchase_expense", voucher_id,
          detail={"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id})
    exp = dict(ctx.conn.execute(select(t.expense).where(t.expense.c.id == voucher_id)).mappings().one())
    return _expense_result(ctx, exp)


def expense_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.expense).where(t.expense.c.operation_key == key)).mappings().first()
    return None if row is None else _expense_result(ctx, dict(row))
