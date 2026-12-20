"""Throwaway books for tests: a seeded database per seed, a
fresh copy per test, and table pictures to compare the books.

Only the runner's own databases and logins are made, and ``close`` drops
them all. The server login in the URL can create databases and logins.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

# How long the seed copy waits for its template when another run uses it
# at that moment: PostgreSQL refuses the copy with "source
# database ... is being accessed by other users" (SQLSTATE 55006) while
# any session is connected to the template. Only that error waits, and
# only up to TEMPLATE_WAIT_SECONDS; any other error raises at once.
TEMPLATE_WAIT_SECONDS = 60.0
TEMPLATE_RETRY_SLEEP = 0.2


def server_url() -> str:
    """The database server the runner makes its books on: the eval server,
    else the test server. On a file books run (ERPCLAW_SQLITE_TEST_URL set)
    the one local test file URL names the place instead; it comes first."""
    url = os.environ.get("ERPCLAW_SQLITE_TEST_URL") or os.environ.get("ERPCLAW_EVAL_PG_URL") \
        or os.environ.get("ERPCLAW_PG_TEST_URL")
    if not url:
        raise RuntimeError("set ERPCLAW_SQLITE_TEST_URL, ERPCLAW_EVAL_PG_URL or ERPCLAW_PG_TEST_URL")
    return url


def checkpoint_sqlite_file(path) -> None:
    """Fold the WAL of one file into its main file (trial copies use it)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        conn.close()


def copy_sqlite_file(src, dst) -> None:
    """A WAL-safe copy of one books file: checkpoint the source, copy the
    main file only, drop side files on the copy. Engines on the source
    must be disposed first. Same rule as tests/conftest.py."""
    src, dst = Path(src), Path(dst)
    checkpoint_sqlite_file(src)
    if os.path.realpath(str(src)) != os.path.realpath(str(dst)):
        shutil.copyfile(str(src), str(dst))
    for suffix in ("-wal", "-shm"):
        Path(str(dst) + suffix).unlink(missing_ok=True)


def default_tests_dir() -> str | None:
    """The folder of recorded trials, from the environment variable only."""
    return os.environ.get("ERPCLAW_ACCEPTANCE_TESTS") or None


def _check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise ValueError(f"not a database or login name: {name!r}")
    return name


def _template_in_use(exc: OperationalError) -> bool:
    """Whether the error is PostgreSQL refusing the copy because another
    session is connected to the template (SQLSTATE 55006): the one
    error the copy waits for. The state rides on the driver's error
    (``sqlstate`` on psycopg 3, ``pgcode`` on psycopg2); the message
    matches it either way."""
    orig = getattr(exc, "orig", None)
    state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if state is not None and str(state) == "55006":
        return True
    return "is being accessed by other users" in str(exc)


@dataclass
class Trial:
    """One test's books: a copy of its seed, opened as the runtime login."""

    engine: Engine
    url: str
    name: str


class Books:
    """One run's throwaway books on the server of ``server_url``: each seed
    built once in its own database, each test's books a copy of it opened
    with the runtime login. ``close`` drops every database this run made,
    then the login.

    A SQLite file URL picks the file edition of the same API: each seed is
    one .db file beside the test file, each trial a WAL-safe copy of it,
    opened through the one file URL. There is no role and no admin engine;
    ``close`` unlinks every file this run made. PostgreSQL is unchanged."""

    def __init__(self, server_url: str):
        from erpclaw_core import dialect
        from erpclaw_core.db import require_postgresql

        self.sqlite = dialect.is_sqlite_url(server_url)
        self.prefix = f"erpclaw_ot_{secrets.token_hex(4)}"
        self.role = f"{self.prefix}_rt"
        self.password = secrets.token_hex(16)
        self.made: list[str] = []
        self.engines: list[Engine] = []
        self.role_made = False
        self.trials = 0
        if self.sqlite:
            dialect.require_sqlite_url(server_url)
            parsed = make_url(server_url)
            if "_test" not in (parsed.database or ""):
                raise RuntimeError("a SQLite trial URL must name a *_test file")
            self.server = parsed
            self._sqlite_dir = Path(parsed.database).parent
            self.admin = None
            return
        self.server = make_url(require_postgresql(server_url))
        self.admin = create_engine(self.server.render_as_string(hide_password=False),
                                   isolation_level="AUTOCOMMIT", poolclass=NullPool)

    def _sqlite_path(self, name: str) -> Path:
        """The file for one seed or trial name, beside the test file."""
        return self._sqlite_dir / f"{name}{Path(self.server.database or 'books.db').suffix or '.db'}"

    def _sqlite_url(self, name: str) -> str:
        return "sqlite:///" + str(self._sqlite_path(name))

    def _db_url(self, database: str, runtime: bool = False) -> str:
        if self.sqlite:
            return self._sqlite_url(database)
        url = self.server.set(database=database)
        if runtime:
            url = url.set(username=self.role, password=self.password)
        return url.render_as_string(hide_password=False)

    def ensure_role(self) -> None:
        if self.sqlite or self.role_made:
            return
        with self.admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{self.role}" LOGIN PASSWORD \'{self.password}\'')
        self.role_made = True

    def create_database(self, name: str, template: str = "template0") -> str:
        _check_name(name)
        if self.sqlite:
            path = self._sqlite_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if template == "template0":
                path.touch()
            else:
                copy_sqlite_file(self._sqlite_path(template), path)
            if name not in self.made:
                self.made.append(name)
            return name
        self.ensure_role()
        deadline = time.monotonic() + TEMPLATE_WAIT_SECONDS
        while True:
            try:
                with self.admin.connect() as conn:
                    conn.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
            except OperationalError as exc:
                if not _template_in_use(exc) or time.monotonic() >= deadline:
                    raise
                time.sleep(TEMPLATE_RETRY_SLEEP)
                continue
            break
        self.made.append(name)
        return name

    def open(self, database: str, runtime: bool = False) -> Engine:
        """An engine on one of this run's databases, tracked for disposal.
        Seed databases are built through this so the first copy finds no
        session open on them."""
        from erpclaw_core.db import make_engine

        if self.sqlite:
            engine = make_engine(self._sqlite_url(database))
            got = engine.url.database or ""
            if os.path.realpath(got) != os.path.realpath(str(self._sqlite_path(database))):
                engine.dispose()
                raise RuntimeError(f"connected to {got}, not {self._sqlite_path(database)}")
            self.engines.append(engine)
            return engine
        self.ensure_role()
        engine = make_engine(self._db_url(database, runtime=runtime))
        with engine.connect() as conn:
            got_db, got_user = conn.exec_driver_sql(
                "SELECT current_database(), current_user").one()
        if got_db != database or (runtime and got_user != self.role):
            engine.dispose()
            raise RuntimeError(f"connected to {got_db} as {got_user}, not {database}")
        self.engines.append(engine)
        return engine

    def _close_engine(self, engine: Engine) -> None:
        try:
            engine.dispose()
        finally:
            if engine in self.engines:
                self.engines.remove(engine)

    def trial(self, seed_db: str) -> Trial:
        """A new copy of the seed database, opened with the runtime login."""
        if self.sqlite:
            wanted = str(self._sqlite_path(seed_db))
            for engine in [e for e in self.engines
                           if os.path.realpath(e.url.database or "") == os.path.realpath(wanted)]:
                self._close_engine(engine)
            self.trials += 1
            name = f"{self.prefix}_t{self.trials}"
            self.create_database(name, template=seed_db)
            engine = self.open(name, runtime=True)
            return Trial(engine=engine, url=self._sqlite_url(name), name=name)
        for engine in [e for e in self.engines if e.url.database == seed_db]:
            self._close_engine(engine)
        self.trials += 1
        name = f"{self.prefix}_t{self.trials}"
        self.create_database(name, template=seed_db)
        engine = self.open(name, runtime=True)
        return Trial(engine=engine, url=self._db_url(name, runtime=True), name=name)

    def finish(self, trial: Trial) -> None:
        """Close a trial's books and drop its database."""
        self._close_engine(trial.engine)
        if self.sqlite:
            for suffix in ("", "-wal", "-shm"):
                Path(str(self._sqlite_path(trial.name)) + suffix).unlink(missing_ok=True)
            if trial.name in self.made:
                self.made.remove(trial.name)
            return
        with self.admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{trial.name}" WITH (FORCE)')
        if trial.name in self.made:
            self.made.remove(trial.name)

    def _drop_database(self, name: str) -> None:
        if self.sqlite:
            for suffix in ("", "-wal", "-shm"):
                Path(str(self._sqlite_path(name)) + suffix).unlink(missing_ok=True)
            if name in self.made:
                self.made.remove(name)
            return
        with self.admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        if name in self.made:
            self.made.remove(name)

    def close(self) -> None:
        """Drop every database this run made, then the login. Nothing of the
        run is left afterwards."""
        try:
            for engine in reversed(list(self.engines)):
                self._close_engine(engine)
            for name in reversed(list(self.made)):
                self._drop_database(name)
            if self.role_made:
                with self.admin.connect() as conn:
                    conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{self.role}"')
                self.role_made = False
        finally:
            if self.admin is not None:
                self.admin.dispose()


def picture(engine: Engine) -> dict:
    """A picture of every table of ``backup.books_tables``: ``{table:
    {primary key: row}}``, values as text."""
    from erpclaw_core import backup

    out: dict = {}
    with engine.connect() as conn:
        for table in backup.books_tables(conn):
            pk = [c.name for c in table.primary_key.columns]
            rows = conn.execute(select(table).order_by(
                *[table.c[c] for c in pk])).mappings()
            pictured = {}
            for record in rows:
                row = {k: (None if v is None else str(v)) for k, v in record.items()}
                key = row[pk[0]] if len(pk) == 1 else tuple(row[c] for c in pk)
                pictured[key] = row
            out[table.name] = pictured
    return out


def changed(before: dict, after: dict) -> dict:
    """Only the tables that differ, each with ``added``, ``removed`` and
    ``changed`` rows."""
    out = {}
    for table in sorted(set(before) | set(after)):
        old, new = before.get(table, {}), after.get(table, {})
        if old == new:
            continue
        out[table] = {
            "added": [new[k] for k in new.keys() - old.keys()],
            "removed": [old[k] for k in old.keys() - new.keys()],
            "changed": [new[k] for k in new.keys() & old.keys() if new[k] != old[k]],
        }
    return out


def _is_zero(text: str | None) -> bool:
    if text is None:
        return True
    try:
        return Decimal(text) == 0
    except (InvalidOperation, ValueError):
        return "[1-9]" not in text


def new_ledger_lines(before: dict, after: dict) -> list[dict]:
    """Every new row of ``ledger_entry``: account number and name as the
    chart has them, ``side`` and ``amount`` from ``functional_debit`` and
    ``functional_credit``, ``party`` when the line has one."""
    old = before.get("ledger_entry", {})
    new = after.get("ledger_entry", {})
    accounts = after.get("account", {})
    parties = after.get("party", {})
    lines = []
    for key in new.keys() - old.keys():
        row = new[key]
        account = accounts.get(row.get("account_id"), {})
        party_name = None
        if row.get("party_id") is not None:
            party_name = parties.get(row["party_id"], {}).get("name")
        if not _is_zero(row.get("functional_debit")):
            side, amount = "debit", row.get("functional_debit")
        else:
            side, amount = "credit", row.get("functional_credit")
        lines.append({"account": account.get("number"), "name": account.get("name"),
                      "side": side, "amount": amount, "party": party_name})
    return lines
