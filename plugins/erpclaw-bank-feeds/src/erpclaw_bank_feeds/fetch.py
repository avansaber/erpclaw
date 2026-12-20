"""Fetch the bank lines: the connector's poll, its day budget, the staged lines.

`fetch_bank_lines` asks the person's SimpleFIN access address for the
accounts' lines in the window and stages each final line, once for its
connection, account and provider line id. At most four requests a day for
each connection; the shared morning run spends at most one, only when the
day has no fetch yet, and stays quiet when no connection exists yet. The
first fetch of a connection makes it with the given label.

A bound provider account keeps the currency it was bound with: the import
trusts that currency. When the provider later gives another one, the fetch
stages none of that account's lines and names the account in its answer.

The fetch writes only the connector's own state tables: the connection, the
account map and the staged lines. It posts nothing and makes no card.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect, money, outside_runs
from erpclaw_core.common import Ctx, new_id, now
from erpclaw_core.contracts import Amount, Contract, Input, Result
from erpclaw_core.declarations import Poll, ToolPlace

from . import tables as t
from .simplefin import Accounts, accounts, spend_budget

NAME = "fetch_bank_lines"

DESCRIPTION = ("Fetch the latest bank lines from your SimpleFIN Bridge account and stage them "
               "for import. At most 4 fetches a day; the morning run spends at most 1. "
               "Staged lines wait for the import card; nothing posts.")

WINDOW_DAYS = 90
OVERLAP_DAYS = 5


class FetchBankLines(Input):
    connection: str | None = Field(
        default=None, min_length=1, max_length=60,
        description="The feed connection's label. Empty fetches the books' connection.")


CURRENCY_MISMATCH = "feed_currency_mismatch"


@dataclass
class Staged:
    """What one fetch staged: the new sums by account in the provider's order, the new
    lines' count, the newest final day staged accounts held, and the bound accounts
    whose currency the provider changed."""

    sums: list[tuple[str, str, Decimal]]  # name, currency, new subtotal
    count: int
    newest: date | None
    mismatched: list[tuple[str, str, str]]  # name, provider currency, bound currency


def _start(today: date, newest_posted: date | None) -> int:
    """The window's start in Unix seconds: 90 days back on the first fetch, else 5 days
    before the newest final line seen, never earlier than 90 days back."""
    earliest = today - timedelta(days=WINDOW_DAYS)
    if newest_posted is None:
        first = earliest
    else:
        first = max(earliest, newest_posted - timedelta(days=OVERLAP_DAYS))
    return int(datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp())


def _is_tick() -> bool:
    """Whether the current run is the shared morning run rather than an asked fetch."""
    info = outside_runs.current()
    return info is not None and info.kind == "tick"


def _nothing(label: str, text: str) -> Result:
    """A fetch that asked for nothing: the same answer shape with zeros."""
    return Result(text, {"connection": label, "staged": 0, "total": "0.00", "pending": 0,
                         "errors": [], "unbound": [], "refused": []}, [], [])


def _connection_row(ctx: Ctx) -> dict | None:
    row = ctx.conn.execute(select(t.connection).where(
        t.connection.c.company_id == ctx.company_id)).mappings().first()
    return None if row is None else dict(row)


def _keep_map(ctx: Ctx, connection_id: str, account) -> str | None:
    """Keep the provider account's map row current, and say when its lines must wait.

    A new provider account gets an unbound row. The name follows the provider
    on every row; the currency follows it only while the row is unbound. A
    bound row keeps the currency it was bound with, and when the provider now
    gives another one the bound currency is returned so the account's lines
    stay out. Else None.
    """
    found = ctx.conn.execute(select(t.account_map).where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.connection_id == connection_id,
        t.account_map.c.provider_account_id == account.account_id)).mappings().first()
    if found is None:
        ctx.conn.execute(t.account_map.insert().values(
            id=new_id(), company_id=ctx.company_id, connection_id=connection_id,
            provider_account_id=account.account_id, name=account.name,
            currency=account.currency, bank_account_id=None))
        return None
    if found["name"] != account.name:
        ctx.conn.execute(t.account_map.update().where(
            t.account_map.c.company_id == ctx.company_id,
            t.account_map.c.id == found["id"]).values(name=account.name))
    if found["currency"] == account.currency:
        return None
    if found["bank_account_id"] is not None:
        return found["currency"]
    ctx.conn.execute(t.account_map.update().where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.id == found["id"]).values(currency=account.currency))
    return None


def _stage(ctx: Ctx, connection_id: str, fetched: Accounts) -> Staged:
    """Stage each final line not yet staged for its connection, account and line id.

    A line already there in any state is left as it is. Only new lines count
    toward the sums. A bound account whose currency the provider changed stages
    nothing and does not move the newest day, so its lines come again once it
    is sorted out.
    """
    sums: list[tuple[str, str, Decimal]] = []
    mismatched: list[tuple[str, str, str]] = []
    count = 0
    newest: date | None = None
    moment = now()
    for account in fetched.accounts:
        bound_currency = _keep_map(ctx, connection_id, account)
        if bound_currency is not None:
            mismatched.append((account.name, account.currency, bound_currency))
            continue
        have = set(ctx.conn.execute(select(t.staged_line.c.provider_line_id).where(
            t.staged_line.c.company_id == ctx.company_id,
            t.staged_line.c.connection_id == connection_id,
            t.staged_line.c.provider_account_id == account.account_id)).scalars())
        subtotal = Decimal(0)
        fresh = False
        for line in account.lines:
            if newest is None or line.day > newest:
                newest = line.day
            if line.line_id in have:
                continue
            ctx.conn.execute(t.staged_line.insert().values(
                id=new_id(), company_id=ctx.company_id, connection_id=connection_id,
                provider_account_id=account.account_id, provider_line_id=line.line_id,
                line_date=line.day, currency=account.currency, amount=line.amount,
                description=line.description, fetched_at=moment))
            have.add(line.line_id)
            subtotal += line.amount
            count += 1
            fresh = True
        if fresh:
            sums.append((account.name, account.currency, subtotal))
    return Staged(sums, count, newest, mismatched)


def _unbound(ctx: Ctx, connection_id: str) -> list[str]:
    """The names of the connection's provider accounts with no bank account, by name."""
    return list(ctx.conn.execute(select(t.account_map.c.name).where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.connection_id == connection_id,
        t.account_map.c.bank_account_id.is_(None)).order_by(t.account_map.c.name)).scalars())


def _count_word(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _answer(label: str, fetched: Accounts, staged: Staged, unbound: list[str]) -> Result:
    """The fetch's answer: the new lines' count and sum, the pending count, the
    provider's messages, and the provider accounts with no bank account."""
    total = sum((subtotal for _, _, subtotal in staged.sums), Decimal("0.00"))
    refused = [{"account": name, "currency": currency, "bank_currency": bound,
                "code": CURRENCY_MISMATCH} for name, currency, bound in staged.mismatched]
    data = {"connection": label, "staged": staged.count, "total": f"{total:f}",
            "pending": fetched.pending, "errors": list(fetched.errors), "unbound": unbound,
            "refused": refused}
    amounts: list[Amount] = []
    figures: list[str] = []
    if staged.count == 0:
        text = f"No new bank lines from {label}."
    else:
        shown = "; ".join(f"{name} {money.fmt(subtotal, currency)} {currency}"
                          for name, currency, subtotal in staged.sums)
        text = (f"{_count_word(staged.count, 'new bank line', 'new bank lines')} "
                f"from {label}: {shown}.")
        for name, currency, subtotal in staged.sums:
            figures.append(money.fmt(subtotal, currency))
            amounts.append(Amount("staged", name, f"{subtotal:f}", currency))
    if fetched.pending:
        text += f" {_count_word(fetched.pending, 'pending line', 'pending lines')} not staged."
    if fetched.errors:
        text += " The provider reported: " + "; ".join(fetched.errors) + "."
    for name, currency, bound in staged.mismatched:
        text += (f" {name} now comes in {currency}, but its bank account is in {bound}; "
                 "its lines were not staged.")
    if unbound:
        text += " Not bound to a bank account: " + ", ".join(unbound) + "."
    return Result(text, data, figures, amounts)


def run_fetch(ctx: Ctx, inp: FetchBankLines) -> Result:
    """Fetch and stage the final lines within the day budget.

    The spend commits in a transaction of its own, so the day budget keeps
    the request even when the call then fails.
    """
    today = ctx.today
    row = _connection_row(ctx)
    if row is None:
        if _is_tick():
            return _nothing("", "No bank feed connection yet; nothing was fetched.")
    elif _is_tick() and row["fetch_day"] == today and (row["fetches"] or 0) > 0:
        return _nothing(row["label"], f"{row['label']} has already fetched today; "
                                     "nothing more was fetched.")
    with dialect.independent_transaction(ctx.conn) as conn:
        spent = spend_budget(conn, ctx.company_id, inp.connection, today)
    fetched = accounts(ctx, spent, _start(today, spent["newest_posted"]))
    staged = _stage(ctx, spent["id"], fetched)
    if staged.newest is not None and (spent["newest_posted"] is None
                                      or staged.newest > spent["newest_posted"]):
        newest_posted: date | None = staged.newest
    else:
        newest_posted = spent["newest_posted"]
    ctx.conn.execute(t.connection.update().where(
        t.connection.c.id == spent["id"]).values(
            last_fetch_at=now(), newest_posted=newest_posted))
    return _answer(spent["label"], fetched, staged, _unbound(ctx, spent["id"]))


FETCH_BANK_LINES_CONTRACT = Contract(
    NAME, "bank_feeds", "read", DESCRIPTION, FetchBankLines, run=run_fetch, amounts=("staged",))

CONTRACTS = [FETCH_BANK_LINES_CONTRACT]
SERVICES = []

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="bank_feeds", place=700)},
    "poll": Poll(read=NAME, calls=1, seconds=60),
}
