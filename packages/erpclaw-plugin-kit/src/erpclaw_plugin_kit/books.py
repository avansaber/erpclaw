"""The books of a kit run: fresh books for the checks, or existing books for an upgrade."""
from __future__ import annotations

import os
from pathlib import Path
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
        if parts.scheme == "sqlite":
            database = Path(parts.path).stem
        else:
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
    from erpclaw_core import dialect

    with engine.begin() as conn:
        dialect.drop_user_objects(conn)


def make_company(engine, name: str) -> None:
    """A made-up company on a kit run's empty database, made as demo books, with the app under test switched on.

    New books record an app of another publisher switched off. A kit run stands for books whose owner
    switched it on, so that its cards can be played. A country pack stays off until its own setup.
    """
    from erpclaw_core.manifest import PUBLISHER
    from erpclaw_core.plugins import REGISTRY, enable_plugin
    from erpclaw_core.setup import create_company

    create_company(engine, name, demo=True)
    with engine.begin() as conn:
        off = {n for n, status in conn.exec_driver_sql("SELECT name, status FROM plugin_install").all()
               if status == "disabled"}
        for n in REGISTRY.order:  # dependencies first
            p = REGISTRY.plugins[n]
            if n in off and p.manifest.publisher != PUBLISHER and p.kind != "country-pack":
                enable_plugin(conn, n)


def fresh_books(url: str):
    """Fresh made-up books on a `_test` database: dropped, one company, marked demo."""
    from erpclaw_core import dialect
    from erpclaw_core.db import make_engine, mark_demo

    check_test_database(url)
    engine = make_engine(url, create=True)
    try:
        with engine.connect() as conn:
            actual = dialect.database_name(conn)
        if not actual.endswith("_test"):
            raise ValueError(f"connected to {actual!r}, not a *_test database")
        _drop_everything(engine)
        make_company(engine, "Kit Books")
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
