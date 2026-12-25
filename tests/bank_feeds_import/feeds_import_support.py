"""Shared by the feed bind and import tests: books, provider replies, the fetch that stages lines, row readers.

Staged lines come only from the fetch, answering with replies written here in the provider's shape.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core.plugins import REGISTRY
from tests.support.outside_replay import write_reply

BRIDGE = "bridge.simplefin.org"
LABEL = "main-feed"
TODAY = "2026-11-15"


def open_books(monkeypatch, tmp_path):
    """New books of one company, today fixed, and an empty folder of provider replies; yields the engine."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    folder = tmp_path / "replies"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    eng = empty_books()
    try:
        setup.create_company(eng, "Feed Co")
        db.mark_demo(eng)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _unix(day_iso: str) -> int:
    day = datetime.fromisoformat(day_iso).replace(tzinfo=timezone.utc)
    return int(day.timestamp())


def line(line_id: str, day_iso: str, amount: str, description: str) -> dict:
    """One final provider transaction."""
    return {"id": line_id, "posted": _unix(day_iso), "amount": amount, "description": description}


def account(acct_id: str, name: str, lines: list, currency: str = "USD") -> dict:
    """One provider account with its transactions."""
    return {"id": acct_id, "name": name, "currency": currency, "balance": "0.00",
            "balance-date": _unix(TODAY), "transactions": lines}


def fetch(engine, accounts: list, n: int) -> dict:
    """The n-th fetch of the day, answered with these accounts; returns the fetch's data."""
    write_reply(os.environ["ERPCLAW_OUTSIDE_REPLAY_DIR"], BRIDGE, "GET", "accounts",
                {"errlist": [], "accounts": accounts}, tag=LABEL, n=n)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, door.person(engine))
    assert answer["kind"] == "read", answer
    return answer["data"]


def propose(engine, tool: str, fields: dict):
    return approvals.propose(engine, REGISTRY.contracts[tool], fields)


def approve(engine, card):
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def bind(engine, provider_account: str, bank_account: str = "1100"):
    """Bind through the approved bind card."""
    return approve(engine, propose(engine, "bind_feed_account", {
        "connection": LABEL, "provider_account": provider_account, "bank_account": bank_account}))


def add_bank_account(engine, name: str) -> str:
    """A new bank account through its own approved card; returns its number."""
    from erpclaw_core import models as m

    approve(engine, propose(engine, "add_bank_account", {"name": name}))
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.name == name)).scalar_one()


def account_id(engine, number: str) -> str:
    from erpclaw_core import models as m

    with engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()


def map_rows(engine) -> dict:
    """The account map rows by provider account id."""
    import erpclaw_bank_feeds.tables as t

    with engine.connect() as conn:
        return {row["provider_account_id"]: dict(row)
                for row in conn.execute(select(t.account_map)).mappings()}


def staged_rows(engine) -> dict:
    """The staged line rows by (provider account id, provider line id)."""
    import erpclaw_bank_feeds.tables as t

    with engine.connect() as conn:
        return {(row["provider_account_id"], row["provider_line_id"]): dict(row)
                for row in conn.execute(select(t.staged_line)).mappings()}


def statements(engine) -> dict:
    """The bank statements by name."""
    from erpclaw_bank import tables as t

    with engine.connect() as conn:
        return {row["name"]: dict(row) for row in conn.execute(select(t.statement)).mappings()}


def close_statement(engine, statement: str) -> None:
    """Book each line of the statement by a transfer with cash, then close it on the bank's balance: a statement
    closes only when no bank line up to its day is open."""
    from erpclaw_bank import tables as t
    from erpclaw_core import models as m

    with engine.connect() as conn:
        has_cash = conn.execute(select(m.account.c.id).where(m.account.c.number == "1110")).first() is not None
        sid = conn.execute(select(t.statement.c.id).where(t.statement.c.name == statement)).scalar_one()
        lines = conn.execute(select(t.statement_line.c.line_date, t.statement_line.c.amount).where(
            t.statement_line.c.statement_id == sid)).all()
    if not has_cash:
        approve(engine, propose(engine, "add_cash_account", {}))
    for line_date, amount in lines:
        source, destination = ("1110", "1100") if amount > 0 else ("1100", "1110")
        approve(engine, propose(engine, "record_transfer", {
            "source": source, "destination": destination, "amount": format(abs(amount), "f"),
            "date": line_date.isoformat()}))
    with engine.connect() as conn:
        bank = conn.execute(select(t.statement_line.c.amount).join(
            t.statement, t.statement.c.id == t.statement_line.c.statement_id).where(
            t.statement_line.c.line_date <= date.fromisoformat(TODAY))).scalars().all()
    approve(engine, propose(engine, "reconcile_account", {
        "account": "1100", "statement": statement, "statement_date": TODAY,
        "closing_balance": format(sum(bank), "f")}))


def card_lines(card) -> dict:
    return {label: value for label, value in card["lines"] if label not in ("Company", "Date")}


def card_figures(card) -> dict:
    """The card's amounts in its lines section, by row label."""
    found: dict[str, list[str]] = {}
    for entry in card.get("amounts", []):
        if entry.get("where") == "lines":
            found.setdefault(entry.get("label") or "", []).append(entry.get("value"))
    return found
