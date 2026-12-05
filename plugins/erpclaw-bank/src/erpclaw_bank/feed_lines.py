"""Bank lines from a feed into statements.

A caller that holds staged lines from a provider asks where they go
(`preview_fed_lines`, a read) and then, inside its own approved commit,
hands them over (`take_fed_lines`, a write). The lines go into the
account's open statement: its newest draft statement, whatever its format,
so a file statement still in draft takes them too. Only when the account
has no draft statement is a new one made, named for the account and a
running number of its feed statements. When lines join a statement, its
line count and total take them in, and its date moves forward to the
latest new line's date when that is later; a reconciled statement is never
changed. A line whose provider id is already stored for the account is
skipped. A line that looks like one already stored, or like an earlier
line of the same call, is flagged with the line it may repeat, so the
caller's card can warn. Storing draft lines posts nothing.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.previews import CardRow
from erpclaw_core.text import same_text

from . import tables as t


class FedLine(ServiceModel):
    """One statement line as the feed passed it: money in is above zero."""

    line_id: str = Field(min_length=1, max_length=200)
    date: dt.date
    amount: Money
    description: str = Field(max_length=500)
    reference: str | None = Field(default=None, max_length=140)


class FeedLinesIn(ServiceModel):
    account_id: str = Field(min_length=1, max_length=36)
    source: str = Field(min_length=1, max_length=200)
    card_key: str = Field(min_length=1, max_length=200)
    lines: list[FedLine] = Field(min_length=1, max_length=1000)


class FedPreviewLine(ServiceModel):
    line_id: str
    repeat_of: str | None = None
    skipped: bool


class PreviewFedLinesOut(ServiceModel):
    statement: str
    new_statement: bool
    lines: list[FedPreviewLine] = []
    read_set: list[tuple[str, str]] = []
    card_rows: list[CardRow] = []


class TakeFedLinesOut(ServiceModel):
    statement: str
    added: int = Field(ge=0)
    skipped: int = Field(ge=0)


@dataclass
class StoredLine:
    name: str
    line_no: int
    day: dt.date
    amount: Decimal
    text: str


@dataclass
class FedPlan:
    account: dict
    statement: str
    open_statement: dict | None
    lines: list[tuple[str, str | None, bool]]
    read_set: list[list[str]]


def _plain_zero(value: Decimal) -> Decimal:
    return value.copy_abs() if value == 0 else value


def _account(ctx: Ctx, account_id: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal("That bank account is not in these books.", "account_unknown")
    account = dict(row)
    if account["is_group"] or account["account_type"] != "bank" or account["frozen"]:
        raise Refusal(f"{account['number']} {account['name']} is not a bank account.",
                      "account_not_bank")
    return account


def _feed_count(ctx: Ctx, account_id: str) -> int:
    return ctx.conn.execute(select(func.count()).select_from(t.statement).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.account_id == account_id,
        t.statement.c.format == "feed")).scalar() or 0


def _open_statement(ctx: Ctx, account_id: str) -> dict | None:
    """The account's newest draft statement, of any format, or None."""
    row = ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.account_id == account_id,
        t.statement.c.status == "draft")
        .order_by(t.statement.c.created_at.desc(), t.statement.c.id.desc())
        .limit(1)).mappings().first()
    return dict(row) if row is not None else None


def _stored_ids(ctx: Ctx, account_id: str, wanted: set[str]) -> set[str]:
    """The wanted provider ids already stored for the account."""
    if not wanted:
        return set()
    rows = ctx.conn.execute(select(t.statement_line.c.feed_line_id)
                            .join(t.statement,
                                  t.statement.c.id == t.statement_line.c.statement_id)
                            .where(t.statement.c.company_id == ctx.company_id,
                                   t.statement.c.account_id == account_id,
                                   t.statement_line.c.feed_line_id.in_(sorted(wanted)))
                            .distinct()).scalars()
    return {value for value in rows if value}


def _stored_lines(ctx: Ctx, account_id: str) -> list[StoredLine]:
    rows = ctx.conn.execute(select(t.statement.c.name, t.statement.c.created_at,
                                   t.statement.c.id,
                                   t.statement_line.c.line_no, t.statement_line.c.line_date,
                                   t.statement_line.c.amount, t.statement_line.c.description)
                            .join(t.statement,
                                  t.statement.c.id == t.statement_line.c.statement_id)
                            .where(t.statement.c.company_id == ctx.company_id,
                                   t.statement.c.account_id == account_id)
                            .order_by(t.statement.c.created_at, t.statement.c.id,
                                      t.statement_line.c.line_no)).all()
    return [StoredLine(name=row.name, line_no=row.line_no, day=row.line_date,
                       amount=row.amount, text=row.description) for row in rows]


def _read_set(ctx: Ctx, account_id: str) -> list[list[str]]:
    statement_ids = list(ctx.conn.execute(select(t.statement.c.id).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.account_id == account_id).order_by(t.statement.c.id)).scalars())
    line_ids = list(ctx.conn.execute(
        select(t.statement_line.c.id)
        .join(t.statement, t.statement.c.id == t.statement_line.c.statement_id)
        .where(t.statement.c.company_id == ctx.company_id,
               t.statement.c.account_id == account_id).order_by(t.statement_line.c.id)
    ).scalars())
    return ([["company", ctx.company_id], ["account", account_id]]
            + [["bank_statement", sid] for sid in statement_ids]
            + [["bank_statement_line", lid] for lid in line_ids])


def _match(day: dt.date, amount: Decimal, text: str,
           other_day: dt.date, other_amount: Decimal, other_text: str) -> bool:
    return (amount == other_amount and abs((day - other_day).days) <= 3
            and same_text(text, other_text))


def _plan(ctx: Ctx, inp: FeedLinesIn) -> FedPlan:
    account = _account(ctx, inp.account_id)
    for fed in inp.lines:
        if fed.amount.currency != ctx.currency:
            raise Refusal(f"Line {fed.line_id} is in {fed.amount.currency}, "
                          f"but these books are in {ctx.currency}.", "currency_mismatch")
    open_statement = _open_statement(ctx, inp.account_id)
    if open_statement is not None:
        name = open_statement["name"]
    else:
        name = f"feed-{account['number']}-{_feed_count(ctx, inp.account_id) + 1}"
    stored = _stored_ids(ctx, inp.account_id, {fed.line_id for fed in inp.lines})
    kept = _stored_lines(ctx, inp.account_id)
    lines: list[tuple[str, str | None, bool]] = []
    for index, fed in enumerate(inp.lines):
        skipped = fed.line_id in stored
        repeat: str | None = None
        for cand in kept:
            if _match(fed.date, fed.amount.value, fed.description,
                      cand.day, cand.amount, cand.text):
                repeat = f"{cand.name} line {cand.line_no}"
                break
        if repeat is None:
            for earlier_pos, earlier in enumerate(inp.lines[:index]):
                if _match(fed.date, fed.amount.value, fed.description,
                          earlier.date, earlier.amount.value, earlier.description):
                    repeat = f"line {earlier_pos + 1}"
                    break
        lines.append((fed.line_id, repeat, skipped))
    return FedPlan(account, name, open_statement, lines, _read_set(ctx, inp.account_id))


def preview_fed_lines(ctx: Ctx, inp: FeedLinesIn) -> dict:
    """The statement the lines go to, which are already stored, and which may repeat one."""
    plan = _plan(ctx, inp)
    return {"statement": plan.statement, "new_statement": plan.open_statement is None,
            "lines": [{"line_id": line_id, "repeat_of": repeat, "skipped": skipped}
                      for line_id, repeat, skipped in plan.lines],
            "read_set": plan.read_set, "card_rows": []}


def take_fed_lines(ctx: Ctx, inp: FeedLinesIn) -> dict:
    """Store the lines that are not already stored in the account's open statement.

    Runs only in the caller's approved commit. Plans again under the
    account's lock, so two imports for one account run one after the other.
    The lines join the newest draft statement after its last line, and its
    line count, total and date (the latest of its date and the new lines'
    dates) take them in. Without a draft statement a new feed statement is
    made with the next running number. A reconciled statement is never
    changed. When every line is already stored, nothing is written.
    """
    locked = ctx.conn.execute(ledger.for_update(ctx, select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id == inp.account_id))).mappings().first()
    if locked is None:
        raise Refusal("That bank account is not in these books.", "account_unknown")
    plan = _plan(ctx, inp)
    taken = [fed for fed, (_, _, skipped) in zip(inp.lines, plan.lines) if not skipped]
    skipped_count = len(inp.lines) - len(taken)
    if not taken:
        return {"statement": plan.statement, "added": 0, "skipped": skipped_count}
    taken_total = sum((fed.amount.value for fed in taken), Decimal(0))
    latest = max(fed.date for fed in taken)
    if plan.open_statement is None:
        sid = new_id()
        first_no = 1
        ctx.conn.execute(t.statement.insert().values(
            id=sid, company_id=ctx.company_id, account_id=plan.account["id"],
            name=plan.statement, format="feed", currency=ctx.currency,
            statement_date=latest, start_balance=None, end_balance=None,
            total_amount=_plain_zero(taken_total), line_count=len(taken),
            file_sha256=hashlib.sha256(inp.card_key.encode("utf-8")).hexdigest(),
            status="draft", operation_key=inp.card_key, created_at=now()))
    else:
        sid = plan.open_statement["id"]
        first_no = (ctx.conn.execute(select(func.max(t.statement_line.c.line_no)).where(
            t.statement_line.c.company_id == ctx.company_id,
            t.statement_line.c.statement_id == sid)).scalar() or 0) + 1
        changed = ctx.conn.execute(t.statement.update().where(
            t.statement.c.company_id == ctx.company_id,
            t.statement.c.id == sid,
            t.statement.c.status == "draft").values(
            line_count=plan.open_statement["line_count"] + len(taken),
            total_amount=_plain_zero(plan.open_statement["total_amount"] + taken_total),
            statement_date=max(plan.open_statement["statement_date"], latest))).rowcount
        if changed != 1:
            raise Refusal(f"Statement {plan.statement} changed while the lines were "
                          "being stored; nothing was saved.", "conflict")
    for line_no, fed in enumerate(taken, first_no):
        ctx.conn.execute(t.statement_line.insert().values(
            id=new_id(), company_id=ctx.company_id, statement_id=sid,
            currency=ctx.currency, line_no=line_no, line_date=fed.date,
            amount=fed.amount.value, description=fed.description, number=None,
            reference=fed.reference if fed.reference else None,
            feed_line_id=fed.line_id, party_id=None, status="unmatched",
            ofx_info=None))
    audit(ctx, "take_fed_lines", "bank_statement", sid,
          detail={"name": plan.statement, "source": inp.source,
                  "added": len(taken), "skipped": skipped_count})
    return {"statement": plan.statement, "added": len(taken), "skipped": skipped_count}


SERVICES = [
    Service("preview_fed_lines", "read", FeedLinesIn, PreviewFedLinesOut, preview_fed_lines),
    Service("take_fed_lines", "write", FeedLinesIn, TakeFedLinesOut, take_fed_lines),
]
