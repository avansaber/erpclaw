"""One read of the person's SimpleFIN access address: accounts with their final lines.

`accounts` makes the single GET the Bridge answers with every account and its
lines in the window, and turns the answer into accounts, lines, errors and a
pending count. Pending lines never enter: a line marked pending, or with a
posted time of zero, is dropped and counted. The provider's error list is data
and comes back in the answer, beside the lines, so the person always sees it.

A refused access address (401 or 403) is refused with the same words every
time; another 4xx is refused without quoting the provider, whose message can
quote part of a key. Without an answer the read is refused as unavailable.

`spend_budget` resolves the books' one connection and spends one fetch of its
day budget, so the fetch and the key test count the same way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import case, or_, select

from erpclaw_core import connector_call, money, outside
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.connector_call import Answer, refusal_for
from erpclaw_core.dates import day_of_timestamp

from . import tables as t

PLUGIN = "bank_feeds"
KEY_NAME = "simplefin_access_url"
PATH = "accounts"

KEY_REFUSED_TEXT = "SimpleFIN refused the access address. Claim a new one in the ERPClaw app."

BUDGET = 4

_TAG_BAD = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class Line:
    """One final line: the provider's id, the company day, the signed amount, the memo."""

    line_id: str
    day: date
    amount: Decimal
    description: str


@dataclass(frozen=True)
class ProviderAccount:
    """One provider account with its final lines, in the provider's order."""

    account_id: str
    name: str
    currency: str
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Accounts:
    """One accounts answer: the accounts, the provider's messages, the pending count."""

    accounts: tuple[ProviderAccount, ...]
    errors: tuple[str, ...]
    pending: int


def replay_tag(label: str) -> str:
    """The connection's label as a recorded reply's tag: only tag-safe characters stay.

    A label the person typed can hold spaces and other marks a reply name
    cannot; each run of those becomes one dash, and leading dots fall away,
    so the read never fails on the name.
    """
    tag = _TAG_BAD.sub("-", label).lstrip(".")
    return tag or "feed"


def _answer_bad(host: str) -> Refusal:
    """The unreadable-answer refusal: the answer lacked a needed key."""
    refused = refusal_for(Answer(200, None, host, now()))
    assert refused is not None
    return refused


def _provider_errors(data: dict, host: str) -> list[str]:
    """The provider's messages in its order: each errlist entry's msg, then a v1 errors list."""
    errors: list[str] = []
    errlist = data.get("errlist", [])
    if not isinstance(errlist, list):
        raise _answer_bad(host)
    for entry in errlist:
        if not isinstance(entry, dict) or not isinstance(entry.get("msg"), str):
            raise _answer_bad(host)
        errors.append(entry["msg"])
    if "errors" in data:
        v1 = data["errors"]
        if not isinstance(v1, list) or any(not isinstance(text, str) for text in v1):
            raise _answer_bad(host)
        errors.extend(v1)
    return errors


def _line(ctx: Ctx, txn, currency: str, host: str) -> Line | None:
    """One transaction as a final line, or None when it is pending and dropped."""
    if not isinstance(txn, dict):
        raise _answer_bad(host)
    line_id = txn.get("id")
    if not isinstance(line_id, str) or not line_id or len(line_id) > 200:
        raise _answer_bad(host)
    if txn.get("pending") in (True, 1):
        return None
    posted = txn.get("posted")
    if isinstance(posted, bool):
        raise _answer_bad(host)
    if isinstance(posted, Decimal):
        if posted != posted.to_integral_value():
            raise _answer_bad(host)
        posted = int(posted)
    if not isinstance(posted, int) or posted < 0:
        raise _answer_bad(host)
    if posted == 0:
        return None
    raw_amount = txn.get("amount")
    if isinstance(raw_amount, (bool, float)):
        raise _answer_bad(host)
    try:
        amount = money.to_amount(raw_amount, currency, allow_negative=True)
    except money.MoneyError:
        raise _answer_bad(host) from None
    description = txn.get("description")
    if not isinstance(description, str) or len(description) > 500:
        raise _answer_bad(host)
    try:
        day = day_of_timestamp(ctx, posted)
    except (OverflowError, OSError, ValueError):
        raise _answer_bad(host) from None
    return Line(line_id, day, amount, description)


def _provider_account(ctx: Ctx, entry, host: str) -> tuple[ProviderAccount, int]:
    """One account entry with its final lines and its pending count."""
    if not isinstance(entry, dict):
        raise _answer_bad(host)
    account_id = entry.get("id")
    name = entry.get("name")
    currency = entry.get("currency")
    if (not isinstance(account_id, str) or not account_id or len(account_id) > 200
            or not isinstance(name, str) or not name or len(name) > 200
            or not isinstance(currency, str)):
        raise _answer_bad(host)
    code = currency.upper()
    if code not in money.MINOR_UNITS:
        raise _answer_bad(host)
    txns = entry.get("transactions", [])
    if not isinstance(txns, list):
        raise _answer_bad(host)
    lines: list[Line] = []
    pending = 0
    for txn in txns:
        line = _line(ctx, txn, code, host)
        if line is None:
            pending += 1
        else:
            lines.append(line)
    return ProviderAccount(account_id, name, code, tuple(lines)), pending


def accounts(ctx: Ctx, connection, start: int, *, balances_only: bool = False) -> Accounts:
    """Read the connection's accounts with one GET, and parse the answer.

    `start` is the window's start in Unix seconds; with `balances_only` no
    window is sent and the answer holds balances only. Pending lines are
    dropped and counted, never returned.
    """
    params = {"balances-only": "1"} if balances_only else {"start-date": start}
    with outside.for_books(ctx.conn):
        ans = connector_call.call(PLUGIN, KEY_NAME, "GET", PATH, auth="address", params=params,
                                 replay_tag=replay_tag(connection["label"]))
    if ans.status in (401, 403):
        raise Refusal(KEY_REFUSED_TEXT, "key_refused")
    if 400 <= ans.status <= 499:
        refused = refusal_for(ans)
        assert refused is not None
        raise refused
    if not 200 <= ans.status <= 299 or not isinstance(ans.data, dict):
        raise _answer_bad(ans.host)
    data = ans.data
    raw_accounts = data.get("accounts")
    if not isinstance(raw_accounts, list):
        raise _answer_bad(ans.host)
    parsed: list[ProviderAccount] = []
    pending = 0
    for entry in raw_accounts:
        account, dropped = _provider_account(ctx, entry, ans.host)
        parsed.append(account)
        pending += dropped
    return Accounts(accounts=tuple(parsed), errors=tuple(_provider_errors(data, ans.host)),
                    pending=pending)


def budget_refused(label: str, today: date) -> Refusal:
    """The spent day budget, naming the connection and the day it can fetch again."""
    return Refusal(f"{label} has used its {BUDGET} fetches for {today.isoformat()}; "
                   f"it can fetch again on {(today + timedelta(days=1)).isoformat()}.",
                   "fetch_budget_exceeded")


def spend_budget(conn, company_id: str, label: str | None, today: date) -> dict:
    """Resolve the books' connection and spend one fetch of its day budget.

    With no connection yet, one is made with the given label, or "SimpleFIN",
    and the spend is its first fetch. A label that is not the books'
    connection, a connection that is switched off, and a spent day budget are
    refused, changing nothing. The spend stays even when the call then fails.
    """
    row = conn.execute(select(t.connection).where(
        t.connection.c.company_id == company_id)).mappings().first()
    if row is None:
        ident = new_id()
        conn.execute(t.connection.insert().values(
            id=ident, company_id=company_id, label=label or "SimpleFIN", state="active",
            fetch_day=today, fetches=1))
        return dict(conn.execute(select(t.connection).where(
            t.connection.c.id == ident)).mappings().one())
    found = dict(row)
    if label is not None and label != found["label"]:
        raise Refusal(f"There is no bank feed connection {label}; these books use {found['label']}.",
                      "feed_connection_unknown", options=[found["label"]])
    if found["state"] != "active":
        raise Refusal(f"The bank feed connection {found['label']} is switched off, "
                      "so nothing was fetched.", "feed_connection_off")
    if found["fetch_day"] == today and (found["fetches"] or 0) >= BUDGET:
        raise budget_refused(found["label"], today)
    spent = conn.execute(t.connection.update().where(
        t.connection.c.id == found["id"],
        or_(t.connection.c.fetch_day != today, t.connection.c.fetches < BUDGET)).values(
            fetch_day=today,
            fetches=case((t.connection.c.fetch_day == today, t.connection.c.fetches + 1),
                         else_=1)))
    if spent.rowcount == 0:
        raise budget_refused(found["label"], today)
    return dict(conn.execute(select(t.connection).where(
        t.connection.c.id == found["id"])).mappings().one())
