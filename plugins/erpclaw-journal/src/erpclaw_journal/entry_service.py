"""A journal entry as a service for other plugins.

A plugin that books an entry from its own card (an expense from a bank
line, a sign-off balance) plans and writes through here instead of
posting a journal voucher itself. The caller resolves its accounts (by
role, never by number) and passes their ids; the entry runs the card's
own checks on them. The preview runs every check the write runs and
binds its rows through the read set it returns; the write re-plans
under the caller's approved commit.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, model_serializer
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.makers import card_plugin
from erpclaw_core.previews import BudgetRow, PostingLine, PreviewBase

from . import journal


class EntryLineIn(ServiceModel):
    account_id: str
    debit: Money | None = None
    credit: Money | None = None


class EntryIn(ServiceModel):
    date: dt.date
    memo: str | None = Field(default=None, max_length=200)
    lines: list[EntryLineIn] = Field(min_length=2, max_length=20)


class PreviewEntryOut(PreviewBase):
    date: str
    memo: str | None = None
    currency: str
    total_debit: str
    total_credit: str
    budget_rows: list[BudgetRow] = []
    budget_asks: bool = False

    @model_serializer(mode="wrap")
    def _omit_empty_budget(self, dump):
        answer = dump(self)
        if not self.budget_rows:
            answer.pop("budget_rows", None)
        if not self.budget_asks:
            answer.pop("budget_asks", None)
        return answer


class MakeEntryOut(ServiceModel):
    id: str
    number: str
    lines: list[PostingLine] = []


@dataclass
class EntryPlan:
    when: dt.date
    memo: str | None
    accounts: list[dict]
    posting: list[ledger.Line]


def _account(ctx: Ctx, account_id: str, index: int) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal("An account of the entry is not in these books.", "no_account",
                      field=f"lines.{index}.account_id")
    return dict(row)


def _side(ctx: Ctx, money: Money | None, index: int, side: str) -> Decimal:
    if money is None:
        return ledger.ZERO
    if money.currency != ctx.currency:
        raise Refusal(f"The entry is in {ctx.currency}; a line is in {money.currency}.", "currency_mismatch",
                      field=f"lines.{index}.{side}")
    return money.value


def _plan(ctx: Ctx, inp: EntryIn) -> EntryPlan:
    accounts = [_account(ctx, line.account_id, i) for i, line in enumerate(inp.lines)]
    raw = [ledger.Line(acc["id"], debit=_side(ctx, line.debit, i, "debit"),
                       credit=_side(ctx, line.credit, i, "credit"))
           for i, (acc, line) in enumerate(zip(accounts, inp.lines))]
    clean = journal.checked_lines(ctx, inp.date, accounts, raw)
    return EntryPlan(inp.date, inp.memo or None, accounts, clean)


def _lines(plan: EntryPlan) -> list[dict]:
    return [{"account_number": acc["number"], "account_name": acc["name"],
             "debit": format(ln.debit, "f"), "credit": format(ln.credit, "f"), "party": ""}
            for acc, ln in zip(plan.accounts, plan.posting)]


def _read_set(ctx: Ctx, plan: EntryPlan) -> list[tuple[str, str]]:
    period = ledger.find_period(ctx, plan.when)
    return ([("company", ctx.company_id), ("fiscal_period", period["id"])]
            + [("account", acc["id"]) for acc in plan.accounts])


def _card_rows(ctx: Ctx, plan: EntryPlan, total_debit: Decimal, total_credit: Decimal) -> list[dict]:
    card = journal.journal_card(ctx, plan.when, plan.memo, plan.accounts, plan.posting,
                                total_debit, total_credit, [{} for _ in plan.posting], False).card
    return [{"label": label, "value": text} for label, text in card.lines]


def preview_entry(ctx: Ctx, inp: EntryIn) -> dict:
    """What the entry would post, without writing and without taking a number."""
    plan = _plan(ctx, inp)
    total_debit = sum((ln.debit for ln in plan.posting), ledger.ZERO)
    total_credit = sum((ln.credit for ln in plan.posting), ledger.ZERO)
    budget = (journal._budget_preview(ctx, plan.when, plan.posting)
              if any(a["root_type"] == "expense" for a in plan.accounts)
              else {"rows": [], "read_set": [], "asks": False})
    reads = [*[list(row) for row in _read_set(ctx, plan)], *budget["read_set"]]
    return {"date": plan.when.isoformat(), "memo": plan.memo, "currency": ctx.currency,
            "total_debit": format(total_debit, "f"), "total_credit": format(total_credit, "f"),
            "lines": _lines(plan), "read_set": reads,
            "card_rows": _card_rows(ctx, plan, total_debit, total_credit),
            "budget_rows": [{"text": r["text"], "figures": r["figures"]} for r in budget["rows"]], "budget_asks": budget["asks"]}


def make_entry(ctx: Ctx, inp: EntryIn) -> dict:
    """Plan the entry again and post it, in the caller's approved commit."""
    plan = _plan(ctx, inp)
    posting_id, number = journal.write_journal(ctx, plan.when, plan.memo, plan.posting, operation_key=None,
                                               audit_action="make_entry",
                                               audit_extra={"caller": card_plugin(ctx)})
    return {"id": posting_id, "number": number, "lines": _lines(plan)}


SERVICES = [
    Service("preview_entry", "read", EntryIn, PreviewEntryOut, preview_entry),
    Service("make_entry", "write", EntryIn, MakeEntryOut, make_entry),
]
