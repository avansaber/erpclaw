"""Compare the lines of a spend with the live budgets for its posting periods."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import json
from typing import Literal

from sqlalchemy import select

from erpclaw_core import dimensions, models as m
from erpclaw_core.accounts import merged_ids
from erpclaw_core.approval_scope import committing
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.ledger import CLOSING, find_period
from erpclaw_core.money import canonical, fmt
from erpclaw_core.plugin_text import say

from .read import Budget, saved_budgets
from .reports import _sums
from .warnings import record_warning

ZERO = Decimal(0)


class SpendLine(ServiceModel):
    account_id: str
    date: date
    debit: str
    credit: str
    dimensions: dict[str, str] | None = None


class SpendIn(ServiceModel):
    lines: list[SpendLine]
    warn_only: bool = False


class CheckIn(ServiceModel):
    posting_ids: list[str] = []
    lines: list[SpendLine] = []
    document: str
    operation_key: str | None = None
    warn_only: bool = False


class SpendRow(ServiceModel):
    budget_number: str
    budget: str
    actual: str
    spend: str
    left: str
    action: Literal["warn", "stop"]
    over: bool
    text: str
    figures: list[str]


class SpendOut(ServiceModel):
    rows: list[SpendRow]
    read_set: list[tuple[str, str]]
    asks: bool


class Checked(ServiceModel):
    pass


@dataclass(frozen=True)
class Spending:
    day: date
    account: str
    net: Decimal
    tags: frozenset[str]


@dataclass(frozen=True)
class Limit:
    budget: Budget
    period: dict
    account: str

    @property
    def amount(self):
        return self.budget.months[self.period["period_no"] - 1]

    @property
    def month(self):
        return self.period["start_date"].strftime("%B %Y")

    @property
    def tag(self):
        return self.budget.tag["id"] if self.budget.tag else None

    def actual(self, ctx):
        account_id = self.budget.account["id"]
        return _sums(ctx, [account_id], self.period["start_date"], self.period["end_date"], self.tag)[account_id]

    def refuse(self, ctx, actual):
        raise Refusal(f"{self.account} would be {fmt(actual, ctx.currency)} for {self.month}, "
                      f"over its budget of {fmt(self.amount, ctx.currency)}. Nothing was saved.", "budget_stopped")

    def reads(self):
        return [("budget", self.budget.id),
                ("budget_month", self.budget.month_ids[self.period["period_no"] - 1]),
                ("fiscal_period", self.period["id"]), ("fiscal_year", self.budget.year["id"]),
                ("account", self.budget.account["id"]),
                *([("dimension_value", self.tag)] if self.tag else [])]


def _limits(ctx, lines):
    if not lines:
        return
    # Only an expense account can have a budget. This also keeps the
    # opening journal and other balance-sheet-only postings out of the reads.
    a = m.account
    rows = ctx.conn.execute(select(a.c.id, a.c.number, a.c.name).where(
        a.c.company_id == ctx.company_id, a.c.root_type == "expense",
        a.c.id.in_({line.account for line in lines}))).all()
    if not rows:
        return
    budgets = saved_budgets(ctx, live_only=True)
    if not budgets:
        return
    accounts = {}
    for aid, number, name in rows:
        label = f"{number} {name}"
        accounts.update((source, (aid, label)) for source in merged_ids(ctx, aid))
    dates = {line.day for line in lines}
    periods = {day: find_period(ctx, day) for day in sorted(dates)}
    amounts = defaultdict(lambda: ZERO)
    for line in lines:
        amounts[line.account, periods[line.day]["id"], None] += line.net
        for tag in line.tags:
            amounts[line.account, periods[line.day]["id"], tag] += line.net
    for budget in budgets:
        account = accounts.get(budget.account["id"])
        if account is None or budget.year["status"] == "closed":
            continue
        aid, label = account
        matching = {p["id"]: p for p in periods.values() if p["fiscal_year_id"] == budget.year["id"]}
        tag = budget.tag["id"] if budget.tag else None
        for pid, period in matching.items():
            net = amounts[aid, pid, tag]
            if net:
                yield Limit(budget, period, label), net


def _planned_lines(ctx, lines):
    return [Spending(line.date, line.account_id, Decimal(line.debit) - Decimal(line.credit),
                      frozenset(v["id"] for v in dimensions.validate(ctx, line.dimensions).values()))
            for line in lines]


def spend_left(ctx: Ctx, inp: SpendIn) -> dict:
    rows, read_set, asks = [], [], False
    for limit, spend in _limits(ctx, _planned_lines(ctx, inp.lines)):
        if spend <= 0:
            continue
        actual = limit.actual(ctx)
        after = actual + spend
        left = limit.amount - after
        action = "warn" if inp.warn_only else limit.budget.action
        over = left < 0
        if over and action == "stop":
            limit.refuse(ctx, after)
        text = f"{fmt(left, ctx.currency)} for {limit.account} in {limit.month}"
        if limit.budget.tag:
            text += f" ({limit.budget.tag_label})"
        figures = [canonical(left, ctx.currency)]  # the figures of the text, in its order
        if over:
            text += f" · {fmt(-left, ctx.currency)} over budget"
            figures.append(canonical(-left, ctx.currency))
            asks = True
        rows.append({"budget_number": limit.budget.number, "budget": canonical(limit.amount, ctx.currency),
                     "actual": canonical(actual, ctx.currency), "spend": canonical(spend, ctx.currency),
                     "left": canonical(left, ctx.currency), "action": action, "over": over, "text": text,
                     "figures": figures})
        read_set.extend(limit.reads())
    return {"rows": rows, "read_set": [list(row) for row in sorted(set(read_set))], "asks": asks}


def _posted_lines(ctx, posting_ids):
    p, le, ds = m.posting, m.ledger_entry, m.dimension_set
    q = (select(p.c.posting_date, le.c.account_id, le.c.functional_debit, le.c.functional_credit, ds.c.content)
         .select_from(p.join(le, le.c.posting_id == p.c.id)
                      .outerjoin(ds, (ds.c.id == le.c.dimension_set_id) & (ds.c.company_id == p.c.company_id)))
         .where(p.c.company_id == ctx.company_id, p.c.id.in_(posting_ids),
                p.c.reverses_posting_id.is_(None), p.c.voucher_type != CLOSING))
    return [Spending(day, account, debit - credit, frozenset(json.loads(tags).values()) if tags else frozenset())
            for day, account, debit, credit, tags in ctx.conn.execute(q)]


@dataclass
class ApproveBudget:
    periods: dict[str, tuple[Limit, Decimal, Decimal]] = field(default_factory=dict)

    def add(self, limit, net, stop):
        pid = limit.period["id"]
        _, previous, stoppable = self.periods.get(pid, (limit, ZERO, ZERO))
        self.periods[pid] = limit, previous + net, stoppable + (net if stop else ZERO)

    def __call__(self, ctx):
        for limit, net, stoppable in self.periods.values():
            if net > 0:
                actual = limit.actual(ctx)
                if stoppable > 0 and actual > limit.amount:
                    limit.refuse(ctx, actual)


def check_spend(ctx: Ctx, inp: CheckIn) -> dict:
    lines = _posted_lines(ctx, inp.posting_ids) if inp.posting_ids else _planned_lines(ctx, inp.lines)
    limits = list(_limits(ctx, lines))
    if not limits:
        return {}
    approval_id = committing(ctx)
    if approval_id is None:
        raise Refusal(say("plugin_boundary_failed"), "forbidden")
    ap = m.approval
    key = ctx.conn.execute(select(ap.c.operation_key).where(
        ap.c.company_id == ctx.company_id, ap.c.id == approval_id)).scalar_one()
    if inp.operation_key is not None and inp.operation_key != key:
        raise Refusal(say("plugin_boundary_failed"), "forbidden")
    affected = ctx.extra.setdefault("budget_checks", {})
    for limit, net in limits:
        check_key = f"budgets.spend:{limit.budget.id}"
        check = affected.setdefault(check_key, ApproveBudget())
        if net > 0:
            ctx.register_check(check_key, check)
        stop = limit.budget.action == "stop" and not inp.warn_only
        check.add(limit, net, stop)
        if not stop and net > 0:
            actual = limit.actual(ctx)
            if actual > limit.amount:
                # One warning per budget and period in a commit; a later entry keeps the first amount.
                record_warning(ctx, approval_id, key, limit.budget, limit.period, inp.document,
                               actual - limit.amount)
    return {}


SERVICES = [Service("spend_left", "read", SpendIn, SpendOut, spend_left),
            Service("check_spend", "write", CheckIn, Checked, check_spend)]
