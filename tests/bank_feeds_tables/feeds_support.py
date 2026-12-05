"""Shared by the bank feeds tables tests: the branch runner and row helpers."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from sqlalchemy import text
from sqlalchemy.engine import Connection

from erpclaw_core.migrate import CORE_VERSIONS, config

_found = importlib.util.find_spec("erpclaw_bank_feeds")
assert _found is not None and _found.origin is not None
VERSIONS = Path(_found.origin).parent / "migrations" / "versions"

TABLES = ("feed_connection", "feed_account_map", "feed_staged_line")
NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)


def run_branch(conn: Connection) -> None:
    """The bank_feeds branch to its head, on the caller's transaction."""
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    locations = [CORE_VERSIONS]
    locations += [p.migrations for p in REGISTRY.plugins.values() if p.migrations is not None]
    if VERSIONS not in locations:
        locations.append(VERSIONS)
    command.upgrade(config(conn, locations=locations), "bank_feeds@head")


def company_ids(conn: Connection) -> list[str]:
    return list(conn.execute(text("SELECT id FROM company ORDER BY id")).scalars())


def add_company(conn: Connection, ident: str) -> None:
    conn.execute(text("INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, created_at) "
                      "VALUES (:id, :name, 'USD', 1, :now)"), {"id": ident, "name": ident, "now": NOW})


def account_id(conn: Connection, company: str) -> str:
    return conn.execute(text("SELECT id FROM account WHERE company_id = :c ORDER BY number LIMIT 1"),
                        {"c": company}).scalar_one()
