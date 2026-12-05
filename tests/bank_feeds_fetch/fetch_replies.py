"""Shared by the bank feed fetch tests: SimpleFIN-shaped replies, keys and row readers."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select, text

BRIDGE = "bridge.simplefin.org"


def unix(day_iso: str) -> int:
    """Midnight UTC of the day as Unix seconds, as the provider stamps its lines."""
    day = datetime.fromisoformat(day_iso).replace(tzinfo=timezone.utc)
    return int(day.timestamp())


def txn(line_id: str, day_iso: str, amount: str, description: str, *, pending: bool = False,
        posted_zero: bool = False) -> dict:
    """One provider transaction; pending or with a zero posted time when asked."""
    return {"id": line_id, "posted": 0 if posted_zero else unix(day_iso), "amount": amount,
            "description": description, **({"pending": True} if pending else {})}


def provider_account(acct_id: str, name: str, currency: str, txns: list,
                     *, balance: str = "0.00") -> dict:
    """One provider account with its transactions."""
    return {"id": acct_id, "name": name, "currency": currency, "balance": balance,
            "balance-date": unix("2026-11-15"), "transactions": txns}


def balances_account(acct_id: str, name: str, currency: str, *, balance: str = "0.00") -> dict:
    """One provider account as a balances-only answer holds it: no transactions."""
    return {"id": acct_id, "name": name, "currency": currency, "balance": balance,
            "balance-date": unix("2026-11-15")}


def accounts_doc(accounts: list, *, errlist: list | None = None, errors: list | None = None) -> dict:
    """One accounts answer; the errlist and the v1 errors default to empty."""
    doc: dict = {"errlist": errlist if errlist is not None else [], "accounts": accounts}
    if errors is not None:
        doc["errors"] = errors
    return doc


def access_url(user: str, code: str) -> str:
    """An access address holding a user and a code, built in parts."""
    scheme = "https" + ":"
    scheme += "//"
    return scheme + user + chr(58) + code + chr(64) + BRIDGE + "/simplefin"


def plant_key(monkeypatch, user: str = "probe-user", code: str = "probe-code-9") -> None:
    """Hand the read its access address for one test, through the key store."""
    from erpclaw_core import connector_keys
    from erpclaw_core.secrets import SecretValue

    monkeypatch.setattr(connector_keys, "_KEYS", {})
    connector_keys.install({("bank_feeds", "simplefin_access_url"):
                            SecretValue(access_url(user, code))})


def fake_transport(monkeypatch, handler):
    """Replace the send with a recording fake; returns its list of requests."""
    from erpclaw_core import connector_call

    calls = []

    def fake(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(connector_call, "_send_keyed", fake)
    return calls


def connection_row(engine):
    """The books' feed connection row, or None."""
    import erpclaw_bank_feeds.tables as t

    with engine.connect() as conn:
        row = conn.execute(select(t.connection)).mappings().first()
        return None if row is None else dict(row)


def staged_rows(engine) -> list:
    """Every staged line row, oldest first."""
    import erpclaw_bank_feeds.tables as t

    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(select(t.staged_line).order_by(
            t.staged_line.c.line_date, t.staged_line.c.provider_line_id)).mappings()]


def map_rows(engine) -> list:
    """Every account map row, by provider account."""
    import erpclaw_bank_feeds.tables as t

    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(select(t.account_map).order_by(
            t.account_map.c.provider_account_id)).mappings()]


def add_bank_account(engine, owner, name: str = "Harbor Checking") -> str:
    """A new bank account through its own approved card; returns its number."""
    from erpclaw_core import door
    from erpclaw_core import models as m

    card = door.act(engine, "add_bank_account", {"name": name}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.name == name)).scalar_one()


def bind(engine, provider_account_id: str, number: str) -> None:
    """Bind a provider account to the bank account with this number, as the bind card would."""
    from erpclaw_core import models as m

    with engine.begin() as conn:
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.number == number)).scalar_one()
        conn.execute(text("UPDATE feed_account_map SET bank_account_id = :a "
                          "WHERE provider_account_id = :p"),
                     {"a": account_id, "p": provider_account_id})
