"""The books of a kit run: fresh books for the checks, or existing books for an upgrade."""
from __future__ import annotations

import os
from urllib.parse import parse_qs, urlparse

URL_ENV = "ERPCLAW_PG_TEST_URL"
# Query keys that would redirect the connection elsewhere, as the test support refuses them.
OVERRIDES = {"dbname", "database", "service", "options", "host", "hostaddr", "port"}


def database_url(flag: str | None) -> str:
    """The run's database: `--database-url`, else `ERPCLAW_PG_TEST_URL`."""
    url = flag or os.environ.get(URL_ENV)
    if not url:
        raise ValueError("no database: pass --database-url or set ERPCLAW_PG_TEST_URL")
    return url


def _shown(url: str) -> str:
    from erpclaw_core.db import safe_url

    try:
        return safe_url(url)
    except Exception:  # noqa: BLE001 (a repr never fails, and never shows what it could not parse)
        return "<unreadable URL>"


def check_test_database(url: str) -> None:
    """Refuse a database whose name does not end in `_test`, before anything is dropped."""
    try:
        parts = urlparse(url)
        database = parts.path.lstrip("/").split("/", 1)[0] if parts.path else ""
        query = parse_qs(parts.query, keep_blank_values=True)
        overrides = {k.lower() for k in query} & OVERRIDES
    except Exception:  # noqa: BLE001 (an unparsable URL refuses, like a wrong name)
        database, overrides = "", set()
    if not database or not database.endswith("_test") or overrides:
        raise ValueError(f"refusing {_shown(url)}: a kit run drops every table, "
                         "so the database name must end in _test and carry no connection overrides")


def _drop_everything(engine) -> None:
    """Every table and view of the database, the migration version table, and the
    engine's trigger functions: the same empty database the test support leaves."""
    with engine.begin() as conn:
        tables = conn.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()").scalars().all()
        if tables:
            quoted = ", ".join('"' + t.replace('"', '""') + '"' for t in tables)
            conn.exec_driver_sql(f"DROP TABLE {quoted} CASCADE")
        views = conn.exec_driver_sql(
            "SELECT viewname FROM pg_views WHERE schemaname = current_schema()").scalars().all()
        if views:
            quoted = ", ".join('"' + v.replace('"', '""') + '"' for v in views)
            conn.exec_driver_sql(f"DROP VIEW {quoted} CASCADE")
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        for name in conn.exec_driver_sql(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = current_schema() AND p.proname LIKE 'erpclaw%%'").scalars().all():
            conn.exec_driver_sql(f'DROP FUNCTION IF EXISTS "{name.replace(chr(34), chr(34) * 2)}" CASCADE')


def fresh_books(url: str):
    """Fresh made-up books on a `_test` database: dropped, one company, marked demo."""
    from erpclaw_core.db import make_engine, mark_demo
    from erpclaw_core.setup import create_company

    check_test_database(url)
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            actual = conn.exec_driver_sql("SELECT current_database()").scalar()
        if not actual.endswith("_test"):
            raise ValueError(f"connected to {actual!r}, not a *_test database")
        _drop_everything(engine)
        create_company(engine, "Kit Books")
        mark_demo(engine)
    except BaseException:
        engine.dispose()
        raise
    return engine


def open_books(url: str):
    """Existing books, nothing dropped."""
    from erpclaw_core.db import make_engine

    check_test_database(url)
    return make_engine(url)
