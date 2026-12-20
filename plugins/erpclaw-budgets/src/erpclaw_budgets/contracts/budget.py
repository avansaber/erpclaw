"""Approve the creation, change and archiving of a numbered expense budget."""
from __future__ import annotations

from functools import partial
from typing import Literal

from pydantic import Field, StrictInt, model_validator
from sqlalchemy import select

from erpclaw_core import dialect, dimensions, models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import MoneyError, canonical, quantize, to_amount
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from ..read import Budget, saved_budgets
from ..tables import budget, budget_month


BudgetAmount = str | StrictInt


class SetBudget(Input):
    account: str = Field(min_length=1, description="Expense account number or name.")
    year: int = Field(description="Fiscal year label.")
    months: list[BudgetAmount] | None = Field(default=None, min_length=12, max_length=12,
                                     description="Amounts in order from the first fiscal month.")
    year_amount: BudgetAmount | None = Field(default=None, description="Annual amount to split across the fiscal months.")
    action: Literal["warn", "stop"]
    tag_kind: str | None = Field(default=None, min_length=1)
    tag_value: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def check_fields(self):
        if (self.months is None) == (self.year_amount is None):
            raise ValueError("Give either twelve month amounts or one year amount.")
        if (self.tag_kind is None) != (self.tag_value is None):
            raise ValueError("Name both the tag kind and its value.")
        return self


class ArchiveBudget(Input):
    budget: str = Field(min_length=1, description="Saved budget number.")


class ChangeBudget(ArchiveBudget):
    months: list[BudgetAmount] | None = Field(default=None, min_length=12, max_length=12)
    action: Literal["warn", "stop"] | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if self.months is None and self.action is None:
            raise ValueError("Give twelve month amounts or an action to change.")
        return self


def _open(year):
    if year["status"] == "closed":
        raise Refusal(f"{year['label']} is closed; its budgets can be read, not changed.", "budget_year_closed")


def _amounts(ctx: Ctx, months, annual=None):
    try:
        if months is not None:
            return [to_amount(v, ctx.currency) for v in months]
        total = to_amount(annual, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"Give a budget amount in {ctx.currency}. {exc}", "budget_bad_amount") from None
    month = quantize(total / 12, ctx.currency)
    last = total - month * 11
    if last < 0:
        raise Refusal("An even split would leave the last month negative. Give twelve month amounts.",
                      "budget_bad_amount")
    return [month] * 11 + [last]


def _duplicate(saved):
    tag = f" ({saved.tag_label})" if saved.tag else ""
    return Refusal(f"{saved.account_label} already has a budget for {saved.year['label']}{tag}.", "budget_exists")


def _new(ctx: Ctx, inp: SetBudget):
    year = ctx.conn.execute(select(m.fiscal_year).where(
        m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == inp.year)).mappings().first()
    if not year:
        raise Refusal(f"There is no fiscal year {inp.year}.", "no_year")
    _open(year)
    account = find_account(ctx, inp.account)
    if account["root_type"] != "expense" or account["is_group"] or account["frozen"]:
        raise Refusal("Choose a live expense leaf account.", "budget_bad_account")
    tag = None
    if inp.tag_kind is not None:
        resolved = dimensions.validate(ctx, {inp.tag_kind: inp.tag_value})
        (kind, value), = resolved.items()
        tag = {**value, "kind": kind}
    saved = Budget(None, account, year, tag, inp.action, _amounts(ctx, inp.months, inp.year_amount))
    tag_id = tag["id"] if tag else None
    live = ctx.conn.scalar(select(budget.c.id).where(
        budget.c.company_id == ctx.company_id, budget.c.account_id == account["id"],
        budget.c.fiscal_year_id == year["id"], budget.c.tag_value_id == tag_id, ~budget.c.archived))
    if live:
        raise _duplicate(saved)
    absence = state_token(ctx.company_id, account["id"], year["id"], tag_id)
    return saved, [("company", ctx.company_id), ("currency", ctx.currency), ("budget", absence)]


def _plan(ctx, inp):
    if isinstance(inp, SetBudget):
        saved, reads = _new(ctx, inp)
    else:
        saved, = saved_budgets(ctx, inp.budget)
        _open(saved.year)
        if saved.archived:
            raise Refusal(f"{saved.number} is archived.", "budget_archived")
        reads = [("budget", saved.id), *(("budget_month", key) for key in saved.month_ids)]
        if isinstance(inp, ChangeBudget):
            if inp.months is not None:
                saved.months = _amounts(ctx, inp.months)
            if inp.action is not None:
                saved.action = inp.action
        else:
            saved.archived = True
    reads.extend([("account", saved.account["id"]), ("fiscal_year", saved.year["id"])])
    if saved.tag:
        reads.extend([("dimension_type", saved.tag["type_id"]), ("dimension_value", saved.tag["id"])])
    return saved, reads


def preview(ctx, inp):
    saved, _ = _plan(ctx, inp)
    shown = Shown(ctx.currency)
    if saved.number is None:
        shown.title("Set budget")
    else:
        verb = "Archive" if saved.archived else "Change"
        shown.title(f"{verb} budget {saved.number}")
    shown.line("Account", saved.account_label)
    shown.line("Fiscal year", str(saved.year["label"]))
    shown.line("Tag", saved.tag_label or "All spending on this account")
    shown.line("Action", saved.action)
    for month, amount in enumerate(saved.months, 1):
        shown.line(f"Month {month}", f"{shown.amount(amount)} {ctx.currency}")
    shown.line("Year total", f"{shown.amount(sum(saved.months))} {ctx.currency}")
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(saved.year["id"], saved.account["id"], saved.number, ctx.today))


def read_set(ctx, inp):
    return _plan(ctx, inp)[1]


def commit(ctx, inp, key):
    saved, _ = _plan(ctx, inp)
    if isinstance(inp, SetBudget):
        saved.id = new_id()
        saved.number = next_number(ctx, "BUD", ctx.today)
        statement = dialect.insert_on_conflict_do_nothing(
            ctx, budget, index_elements=["company_id", "account_id", "fiscal_year_id", "tag_value_id"],
            index_where=~budget.c.archived)
        result = ctx.conn.execute(statement.values(
            id=saved.id, company_id=ctx.company_id, account_id=saved.account["id"], fiscal_year_id=saved.year["id"],
            tag_value_id=saved.tag["id"] if saved.tag else None, archived=False, number=saved.number,
            action=saved.action).returning(budget.c.id))
        if result.scalar_one_or_none() is None:
            raise _duplicate(saved)
        ctx.conn.execute(budget_month.insert(), [
            {"id": new_id(), "company_id": ctx.company_id, "budget_id": saved.id, "period_no": month,
             "amount": canonical(amount, ctx.currency)}
            for month, amount in enumerate(saved.months, 1)])
        tool, verb = "set_budget", "Set"
    else:
        update = budget.update().where(budget.c.company_id == ctx.company_id, budget.c.id == saved.id)
        if isinstance(inp, ChangeBudget):
            if inp.action is not None:
                ctx.conn.execute(update.values(action=saved.action))
            if inp.months is not None:
                months = budget_month.update().where(budget_month.c.company_id == ctx.company_id,
                                                     budget_month.c.budget_id == saved.id)
                for month, amount in enumerate(saved.months, 1):
                    ctx.conn.execute(months.where(budget_month.c.period_no == month).values(
                        amount=canonical(amount, ctx.currency)))
            tool, verb = "change_budget", "Changed"
        else:
            ctx.conn.execute(update.values(archived=True))
            tool, verb = "archive_budget", "Archived"
    data = {**saved.summary(ctx.currency), "months": [canonical(a, ctx.currency) for a in saved.months]}
    audit(ctx, tool, "budget", saved.id, detail=data)
    return Result(f"{verb} budget {saved.number}.", data)


CONTRACTS = [
    WriteContract(name, "budgets", "write", words, model, preview=preview, read_set=read_set, commit=commit,
                  find_by_operation_key=partial(committed_result, contract=name), moves_money=False, policy_class="ask")
    for name, model, words in (
        ("set_budget", SetBudget, "Set a monthly expense budget for one fiscal year, optionally for one tag."),
        ("change_budget", ChangeBudget, "Change a budget's monthly amounts or its action."),
        ("archive_budget", ArchiveBudget, "Archive a budget and keep its number and amounts."),
    )
]
