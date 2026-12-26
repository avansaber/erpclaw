"""Manual journal entries: balanced hand-booked lines on any leaf accounts.

The input shape and the card are this module's own (the posting rules and the
row rules live in `ledger.post` already, so every money check below runs
through `ledger.check_post` with the exact lines the commit will post; the
preview refuses what `post` would refuse, and mints no number). Amounts
travel as exact decimal text and parse through the ledger's amount parsing.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import dimensions, ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.numbering import next_journal_entry_number
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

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
        "The posting date only if the owner said one or a period, YYYY-MM-DD. "
        "Else leave it empty: today is used."))
    memo: str | None = Field(default=None, max_length=200, description="A short note stored on the entry.")
    lines: list[JournalLine] = Field(max_length=20)


@dataclass
class JournalPlan:
    posting_date: dt.date
    memo: str | None
    accounts: list[dict]  # resolved, in line order
    posting: list[ledger.Line]  # the cleaned lines check_post returns
    total_debit: Decimal
    total_credit: Decimal
    tags: list[dict[str, dict]]  # each line's tags, kind name to value row, in line order


def checked_lines(ctx: Ctx, posting_date: dt.date, accounts: list[dict], raw: list[ledger.Line]) -> list[ledger.Line]:
    """The checks every journal posting runs, for the card and the entry
    service alike: the stock-account refusal, the engine's own texts for
    control, group and frozen accounts, one-sided lines, the balance and the
    period, and the future-date refusal."""
    for acc in accounts:
        if acc["account_type"] == "stock":
            raise Refusal(f"{acc['number']} {acc['name']} can only be changed by stock actions: "
                          "goods received, opening stock, a stock count.", "stock_account")
    # The entry does not exist yet, so no id.
    clean = ledger.check_post(ctx, posting_date, VOUCHER, None, raw)
    if posting_date > ctx.today:
        raise Refusal(FUTURE_TEXT, "future_date")
    return clean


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
    clean = checked_lines(ctx, posting_date, accounts, raw)
    total_debit = sum((ln.debit for ln in clean), ledger.ZERO)
    total_credit = sum((ln.credit for ln in clean), ledger.ZERO)
    return JournalPlan(posting_date, memo, accounts, clean, total_debit, total_credit, tags)


def journal_card(ctx: Ctx, posting_date: dt.date, memo: str | None, accounts: list[dict],
                 posting: list[ledger.Line], total_debit: Decimal, total_credit: Decimal,
                 tags: list[dict[str, dict]], filled_date: bool, budget_rows: list[dict] = ()) -> Preview:
    """The journal card for a plan, for the record card and the entry service
    alike: the same lines, books and token from the same date, memo,
    accounts and amounts."""
    sh = Shown(ctx.currency)
    sh.line("Date", f"{posting_date:%d %b %Y}")
    sh.line("Memo", memo if memo else "None")
    for acc, ln, tag in zip(accounts, posting, tags):
        debit = ln.debit > 0
        text = (f"{'Debit' if debit else 'Credit'} {sh.amount(ln.debit if debit else ln.credit)} "
                f"on {acc['number']} {acc['name']}")
        if tag:
            text += f"; tags {dimensions.card_tags({k: v['name'] for k, v in tag.items()})}"
        sh.line("Line", text)
    sh.line("Total debit", f"{sh.amount(total_debit)} {ctx.currency}")
    sh.line("Total credit", f"{sh.amount(total_credit)} {ctx.currency}")
    show_budget_rows(sh, budget_rows)
    for acc, ln in zip(accounts, posting):
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(ln.debit if debit else ln.credit)}")
    if filled_date:
        iso = posting_date.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    sh.title("Record a journal entry")
    parts: list = [posting_date.isoformat(), memo or ""]
    for acc, ln, tag in zip(accounts, posting, tags):
        parts += [acc["id"], format(ln.debit, "f"), format(ln.credit, "f")]
        parts += [f"{k}={tag[k]['id']}" for k in sorted(tag)]
    return Preview(sh.card(), state_token(*parts))


def _budget_preview(ctx, when, posting):
    lines = [{"account_id": ln.account_id, "date": when.isoformat(),
              "debit": str(ln.debit if ln.functional_debit is None else ln.functional_debit),
              "credit": str(ln.credit if ln.functional_credit is None else ln.functional_credit),
              "dimensions": ln.dimensions} for ln in posting]
    try:
        return call_service(ctx, "journal", "budgets.spend_left", {"lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_journal(ctx: Ctx, inp: RecordJournal) -> Preview:
    plan = _resolve(ctx, inp)
    budget = _budget_preview(ctx, plan.posting_date, plan.posting)
    preview = journal_card(ctx, plan.posting_date, plan.memo, plan.accounts, plan.posting,
                           plan.total_debit, plan.total_credit, plan.tags, inp.date is None, budget["rows"])
    preview.needs = ApprovalNeeds(amount=plan.total_debit)
    dimensions.untagged(ctx, preview.card, [(ln.account_id, ln.dimensions) for ln in plan.posting])
    if budget["asks"]:
        preview.policy_class = "ask"
    return preview


def _result(ctx: Ctx, number: str, posting_date: dt.date, total: Decimal) -> Result:
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(total, 'total', number)} {sh.currency}"
    text = f"Posted journal {number}: {shown} on {posting_date.isoformat()}."
    return Result(text, {"number": number, "total": format(total, "f")}, [shown], sh.amounts)


def write_journal(ctx: Ctx, posting_date: dt.date, memo: str | None, posting: list[ledger.Line], *,
                  operation_key: str | None, audit_action: str = "record_journal",
                  audit_extra: dict | None = None) -> tuple[str, str]:
    """Number checked lines, post them as a journal and write the audit row: (posting id, number). The record
    card (with its operation key) and the entry service (with none: one card may make many entries, and the
    caller's card outcome is the replay guard) both write through here."""
    number = next_journal_entry_number(ctx, posting_date)  # before the chain head, like every caller
    posted = ledger.post(ctx, posting_date, VOUCHER, number, posting, memo=memo, operation_key=operation_key)
    try:
        call_service(ctx, "journal", "budgets.check_spend", {
            "posting_ids": [posted.posting_id], "operation_key": operation_key, "document": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    total = sum((ln.debit for ln in posting), ledger.ZERO)
    detail = {"number": number, "total": format(total, "f")}
    if audit_extra:
        detail.update(audit_extra)
    audit(ctx, audit_action, "posting", posted.posting_id, detail=detail)
    return posted.posting_id, number


def commit_journal(ctx: Ctx, inp: RecordJournal, key: str) -> Result:
    plan = _resolve(ctx, inp)
    _, number = write_journal(ctx, plan.posting_date, plan.memo, plan.posting, operation_key=key)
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
            + [("dimension_value", v["id"]) for tag in plan.tags for v in tag.values()]
            + list(map(tuple, _budget_preview(ctx, plan.posting_date, plan.posting)["read_set"])))


CONTRACT = WriteContract(
    "record_journal", "journal", "write",
    "Book a manual journal entry: two to twenty balanced debit and credit lines.",
    RecordJournal, preview=preview_journal, commit=commit_journal,
    find_by_operation_key=journal_by_key, read_set=read_set_journal,
    amounts=("total",), moves_money=True, policy_class="routine")
