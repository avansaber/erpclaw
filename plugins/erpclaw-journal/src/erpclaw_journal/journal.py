"""Manual journal entries: balanced hand-booked lines on any leaf accounts.

The input shape and the card are the port (Tryton's post rules and ERPNext's
row rules live in `ledger.post` already, so every money check below runs
through `ledger.check_post` with the exact lines the commit will post; the
preview refuses what `post` would refuse, and mints no number). Amounts
travel as exact decimal text and parse through the ledger's amount parsing.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import dimensions, ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.numbering import next_journal_entry_number

VOUCHER = "journal"
FUTURE_TEXT = "A journal entry can't be dated in the future."


def _exact(v):
    """Refuse floats and bools before Pydantic could coerce them to a side."""
    if isinstance(v, (float, bool)):
        raise ValueError("an amount must be exact (text or integer), never floating point")
    return v


# A line side as the model sends it: exact decimal text, a whole number, or null; the ledger parses it.
Side = Annotated[str | int | None, BeforeValidator(_exact)]


class JournalLine(Input):
    account: str = Field(max_length=200, description=(
        "The account as the owner named it: its name in the owner's words (e.g. bank, cash, rent), "
        "or its number if the owner said one. Never send the number and the name together."))
    debit: Side = Field(default=None, description="The debit amount as exact decimal text, or null.")
    credit: Side = Field(default=None, description="The credit amount as exact decimal text, or null.")
    dimensions: dict[str, str] | None = Field(
        default=None, description="The tags for this line, kind name to value name, at most 5.")


class RecordJournal(Input):
    date: dt.date | None = Field(default=None, description=(
        "The posting date that the owner said, YYYY-MM-DD. "
        "Leave empty only when the owner named no date and no period."))
    memo: str | None = Field(default=None, max_length=200, description="A short note stored on the entry.")
    lines: list[JournalLine] = Field(max_length=20)


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


@dataclass
class JournalPlan:
    posting_date: dt.date
    memo: str | None
    accounts: list[dict]  # resolved, in line order
    posting: list[ledger.Line]  # the cleaned lines check_post returns
    total_debit: Decimal
    total_credit: Decimal
    tags: list[dict[str, dict]]  # each line's tags, kind name to value row, in line order


def _resolve(ctx: Ctx, inp: RecordJournal) -> JournalPlan:
    """Everything the entry will write, worked out from the books: the card
    shows it, the read set names its rows and the commit writes it again under
    its locks (so a change refuses or supersedes the card)."""
    if len(inp.lines) < 2:
        raise Refusal("A posting needs at least two lines.", "too_few_lines")
    posting_date = inp.date or ctx.today
    memo = inp.memo or None
    accounts = []
    for i, line in enumerate(inp.lines):
        try:
            accounts.append(find_account(ctx, line.account))
        except Refusal as refusal:
            refusal.data["field"] = f"lines.{i}.account"
            raise
    for acc in accounts:
        if acc["account_type"] == "stock":
            raise Refusal(f"{acc['number']} {acc['name']} can only be changed by stock actions: "
                          "goods received, opening stock, a stock count.", "stock_account")
    tags = []
    for i, line in enumerate(inp.lines):
        try:
            tags.append(dimensions.validate(ctx, line.dimensions))
        except Refusal as refusal:
            refusal.data["field"] = f"lines.{i}.dimensions"
            raise
    raw = [ledger.Line(acc["id"], debit=line.debit if line.debit is not None else ledger.ZERO,
                       credit=line.credit if line.credit is not None else ledger.ZERO,
                       dimensions=line.dimensions)
           for acc, line in zip(accounts, inp.lines)]
    # The engine's own texts for control, group and frozen accounts, one-sided
    # lines, the balance and the period; the entry does not exist yet, so no id.
    clean = ledger.check_post(ctx, posting_date, VOUCHER, None, raw)
    if posting_date > ctx.today:
        raise Refusal(FUTURE_TEXT, "future_date")
    total_debit = sum((ln.debit for ln in clean), ledger.ZERO)
    total_credit = sum((ln.credit for ln in clean), ledger.ZERO)
    return JournalPlan(posting_date, memo, accounts, clean, total_debit, total_credit, tags)


def preview_journal(ctx: Ctx, inp: RecordJournal) -> Preview:
    plan = _resolve(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Date", f"{plan.posting_date:%d %b %Y}")
    sh.line("Memo", plan.memo if plan.memo else "None")
    for acc, ln, tag in zip(plan.accounts, plan.posting, plan.tags):
        debit = ln.debit > 0
        text = (f"{'Debit' if debit else 'Credit'} {sh.amount(ln.debit if debit else ln.credit)} "
                f"on {acc['number']} {acc['name']}")
        if tag:
            text += f"; tags {dimensions.card_tags({k: v['name'] for k, v in tag.items()})}"
        sh.line("Line", text)
    sh.line("Total debit", f"{sh.amount(plan.total_debit)} {ctx.currency}")
    sh.line("Total credit", f"{sh.amount(plan.total_credit)} {ctx.currency}")
    for acc, ln in zip(plan.accounts, plan.posting):
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(ln.debit if debit else ln.credit)}")
    if inp.date is None:
        iso = plan.posting_date.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    sh.title("Record a journal entry")
    parts: list = [plan.posting_date.isoformat(), plan.memo or ""]
    for acc, ln, tag in zip(plan.accounts, plan.posting, plan.tags):
        parts += [acc["id"], format(ln.debit, "f"), format(ln.credit, "f")]
        parts += [f"{k}={tag[k]['id']}" for k in sorted(tag)]
    return Preview(sh.card(), _token(*parts))


def _result(ctx: Ctx, number: str, posting_date: dt.date, total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(total, 'total', number)} {sh.currency}"
    text = f"Posted journal {number}: {shown} on {posting_date.isoformat()}."
    return Result(text, {"number": number, "total": format(total, "f")}, [shown], sh.amounts)


def commit_journal(ctx: Ctx, inp: RecordJournal, key: str) -> Result:
    plan = _resolve(ctx, inp)
    number = next_journal_entry_number(ctx, plan.posting_date)  # before the chain head, like every caller
    posting = ledger.post(ctx, plan.posting_date, VOUCHER, number, plan.posting, memo=plan.memo,
                          operation_key=key)
    audit(ctx, "record_journal", "posting", posting.posting_id,
          detail={"number": number, "total": format(plan.total_debit, "f")})
    return _result(ctx, number, plan.posting_date, plan.total_debit)


def journal_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    total = sum(ctx.conn.execute(select(m.ledger_entry.c.debit).where(
        m.ledger_entry.c.posting_id == row["id"])).scalars(), Decimal("0"))
    return _result(ctx, row["voucher_id"], row["posting_date"], total)


def read_set_journal(ctx: Ctx, inp: RecordJournal) -> list[tuple[str, str]]:
    plan = _resolve(ctx, inp)
    period = ledger.find_period(ctx, plan.posting_date)
    return ([("company", ctx.company_id), ("fiscal_period", period["id"])]
            + [("account", acc["id"]) for acc in plan.accounts]
            + [("dimension_value", v["id"]) for tag in plan.tags for v in tag.values()])


CONTRACT = WriteContract(
    "record_journal", "journal", "write",
    "Book a manual journal entry: two to twenty balanced debit and credit lines.",
    RecordJournal, preview=preview_journal, commit=commit_journal,
    find_by_operation_key=journal_by_key, read_set=read_set_journal,
    amounts=("total",), moves_money=True)
