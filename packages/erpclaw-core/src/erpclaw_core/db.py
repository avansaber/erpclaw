"""Database setup: one SQLAlchemy metadata, on PostgreSQL.

Money is stored as TEXT holding an exact Decimal.
"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import (CheckConstraint, Column, Integer, MetaData, String, Table, create_engine, event, inspect,
                        select, text)
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import QueuePool
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.engine import Engine
from sqlalchemy.types import TypeDecorator

from . import dialect
from .money import MINOR_UNITS, PLAIN, MoneyError, to_decimal

metadata = MetaData()


def _read_decimal(value, sa_dialect) -> Decimal:
    if not dialect.reads_checked(sa_dialect):
        return Decimal(value)
    stored = value if isinstance(value, str) else str(value)
    if not PLAIN.match(stored):
        raise MoneyError(f"not canonical: {stored!r}")
    return Decimal(stored)


class _DecimalText(TypeDecorator):
    """Exact Decimal stored as its plain text, read back as a Decimal. Refuses floats on the way in."""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return format(to_decimal(value), "f")

    def process_result_value(self, value, sa_dialect):
        return None if value is None else _read_decimal(value, sa_dialect)


class Money(_DecimalText):
    """An amount of money: an exact Decimal stored as text."""

    cache_ok = True  # SQLAlchemy reads it from each class's own attributes


class Qty(_DecimalText):
    """A quantity: an exact Decimal stored as text, with its own precision. It counts goods, never money, so the
    money checks do not count it."""

    cache_ok = True


class MoneyText(TypeDecorator):
    """A posted amount: binds only a Decimal in canonical spelling;
    the column's CHECK enforces the currency's exact scale in the database."""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise MoneyError("bind a Decimal")
        text_value = format(value, "f")
        if not PLAIN.match(text_value) or (text_value.startswith("-") and value == 0):
            raise MoneyError(f"not canonical: {text_value!r}")
        return text_value

    def process_result_value(self, value, sa_dialect):
        return None if value is None else _read_decimal(value, sa_dialect)


def scale_check(column: str, currency_column: str) -> str:
    """CHECK: the stored text is canonical and has exactly the currency's scale
    for the currencies in MINOR_UNITS; others are refused."""
    a = column
    pos = f"strpos({a}, '.')"
    shape = f"{a} ~ '^-?(0|[1-9][0-9]*)(\\.[0-9]+)?$' AND {a} !~ '^-0(\\.0+)?$'"
    cases = " ".join(
        f"WHEN '{cur}' THEN {pos} = 0" if exp == 0 else f"WHEN '{cur}' THEN {pos} > 0 AND {pos} = length({a}) - {exp}"
        for cur, exp in sorted(MINOR_UNITS.items()))
    return f"({shape}) AND (CASE {currency_column} {cases} ELSE false END)"


def rate_check(column: str) -> str:
    """CHECK for a rate or quantity: canonical decimal text, positive, at most four decimal places
    (the contract input enforces the same bounds)."""
    a = column
    return f"{a} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,4}})?$' AND {a} ~ '[1-9]'"


def rate8_check(column: str) -> str:
    """CHECK for an exchange rate: canonical decimal text, positive, at most eight decimal places
    (the contract input enforces the same bounds)."""
    a = column
    return f"{a} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,8}})?$' AND {a} ~ '[1-9]'"


def sign_check(column: str, sign: str) -> str:
    """CHECK on an amount's sign, on its canonical text: positive, not_negative or zero."""
    a = column
    neg, nonzero = f"{a} ~ '^-'", f"{a} ~ '[1-9]'"
    return {"positive": f"NOT ({neg}) AND {nonzero}", "not_negative": f"NOT ({neg})", "zero": f"NOT ({nonzero})"}[sign]


class decimal_sum(FunctionElement):
    """Exact SUM over money TEXT, as TEXT.
    No rows gives NULL ("no data"), never zero."""

    type = String()
    inherit_cache = True
    name = "decimal_sum"


@compiles(decimal_sum, "postgresql")
def _pg_sum(element, compiler, **kw):
    return f"CAST(SUM(CAST({compiler.process(element.clauses, **kw)} AS NUMERIC)) AS TEXT)"


@compiles(decimal_sum, "sqlite")
def _sqlite_sum(element, compiler, **kw):
    # SQL sums over money text turn money into float on SQLite. Money sums
    # run in Python there, over the Decimal values the text reads back as.
    raise dialect.SqliteRefused(
        "Money sums run in Python on SQLite, never in SQL. Nothing was changed.")


def data_root() -> Path:
    """Where local mail, the assistant's own store and eval files live: $ERPCLAW_HOME, else ./var."""
    home = os.environ.get("ERPCLAW_HOME")
    return Path(home) if home else Path.cwd() / "var"


class RoleRefused(RuntimeError):
    """The database role or URL is not fit for the command."""


NEEDS_POSTGRESQL = "ERPClaw v3 needs PostgreSQL; see the install notes."


class NotPostgreSQL(RoleRefused):
    """The books URL does not name a PostgreSQL database."""


def require_postgresql(url: str | None) -> str:
    """The URL, when it names a PostgreSQL database; otherwise a refusal with the plain message."""
    from sqlalchemy.engine import make_url

    if not url:
        raise NotPostgreSQL(f"{NEEDS_POSTGRESQL} Set ERPCLAW_DATABASE_URL to the books' postgresql:// URL.")
    try:
        driver = make_url(url).drivername
    except ArgumentError:
        raise NotPostgreSQL(NEEDS_POSTGRESQL) from None
    if driver != "postgresql" and not driver.startswith("postgresql+"):
        raise NotPostgreSQL(NEEDS_POSTGRESQL)
    return url


def database_url() -> str:
    """The runtime's URL: the runtime role's login, from ERPCLAW_DATABASE_URL.

    A SQLite file URL takes the SQLite edition: the file gate runs and
    the URL stands. Any other URL is PostgreSQL's, as today."""
    raw = os.environ.get("ERPCLAW_DATABASE_URL")
    if raw and dialect.is_sqlite_url(raw):
        return dialect.require_sqlite_url(raw)
    return require_postgresql(raw)


def migration_url() -> str:
    """The owner's URL, for the commands that create tables: ERPCLAW_MIGRATION_URL,
    which must name the runtime URL's database with a different role.

    On SQLite there is one file and no second role: the migration
    variable, when set, names the same file, and when unset the
    runtime file URL stands."""
    from sqlalchemy.engine import make_url

    mig = os.environ.get("ERPCLAW_MIGRATION_URL")
    url = database_url()
    if dialect.is_sqlite_url(url):
        if not mig:
            return url
        mig = dialect.require_sqlite_url(mig)
        if make_url(mig).database != make_url(url).database:
            raise RoleRefused("ERPCLAW_MIGRATION_URL and ERPCLAW_DATABASE_URL must name the same database.")
        return mig
    if not mig:
        raise RoleRefused("This command runs as the owner role: set ERPCLAW_MIGRATION_URL.")
    a, b = make_url(url), make_url(mig)
    if (a.host, a.port, a.database) != (b.host, b.port, b.database) or not b.drivername.startswith("postgresql"):
        raise RoleRefused("ERPCLAW_MIGRATION_URL and ERPCLAW_DATABASE_URL must name the same database.")
    if a.username == b.username:
        raise RoleRefused("ERPCLAW_MIGRATION_URL and ERPCLAW_DATABASE_URL must use different roles.")
    return mig


def runtime_role() -> str:
    """The runtime role's name: the user of ERPCLAW_DATABASE_URL.

    SQLite books have no roles, so this is empty there. Callers that
    apply grants already skip them on SQLite."""
    from sqlalchemy.engine import make_url

    url = database_url()
    if dialect.is_sqlite_url(url):
        return ""
    role = make_url(url).username
    if not role:
        raise RoleRefused("ERPCLAW_DATABASE_URL must name the runtime role.")
    return role


@dataclass(frozen=True)
class Runtime:
    """The PostgreSQL runtime role's privileges on one table:
    SELECT, INSERT, UPDATE on the named columns only, DELETE."""

    insert: bool = False
    update: tuple[str, ...] = ()
    delete: bool = False
    # columns granted UPDATE only so the role can lock rows (PostgreSQL needs one for FOR SHARE); the runtime
    # code never writes them (tests/test_runtime_role.py checks both)
    lock: tuple[str, ...] = ()


READ = Runtime()
APPEND = Runtime(insert=True)


OWNER_TABLE = "erpclaw_books"
SETUP_LOCK_KEY = 7_303_615_201  # PostgreSQL advisory lock: one initialization at a time
OWNER_MARK = "erpclaw-engine-books-v1"
DEMO_MARK = "erpclaw-demo-books"  # set only by the demo seed
EVAL_MARK = "erpclaw-eval-books"  # set only by the eval runner's book setup

owner = Table(OWNER_TABLE, metadata, Column("mark", String(64), primary_key=True),
              info={"owner": "core", "runtime": READ})

IDENTITY_TABLE = "books_identity"
UUID_SHAPE = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

# The books' identity: one row, written once when the books are initialised (or by the revision that added it,
# for books made before it). A trigger refuses every UPDATE, DELETE and TRUNCATE, so it never changes; a backup
# carries it and a restore copies it like every other row, so restored books keep the identity of their source.
books_identity = Table(IDENTITY_TABLE, metadata,
                       Column("id", Integer, primary_key=True, autoincrement=False),
                       Column("books_id", String(36), nullable=False),
                       CheckConstraint("id = 1", name="ck_books_identity_one_row"),
                       CheckConstraint(f"books_id ~ '{UUID_SHAPE}'", name="ck_books_identity_uuid"),
                       info={"owner": "core", "runtime": READ})


# Demo books are told by their identity, which never changes: a random version-4 UUID whose version digit, the
# first character of its third group (index 14 of the text, xxxxxxxx-xxxx-Vxxx-xxxx-xxxxxxxxxxxx), is 8 in
# place of 4. Every other way of writing an identity gives 4, so books that were not made as demo books never
# carry it, and nobody can give it to them later.
DEMO_ID_INDEX = 14
DEMO_ID_DIGIT = "8"


def new_books_id(*, demo: bool = False) -> str:
    """A new identity for books: a random version-4 UUID, or for demo books the same with its version digit 8.
    The one place an identity of demo books is made."""
    books_id = str(uuid.uuid4())
    if demo:
        books_id = books_id[:DEMO_ID_INDEX] + DEMO_ID_DIGIT + books_id[DEMO_ID_INDEX + 1:]
    return books_id


def demo_identity(books_id) -> bool:
    """Whether an identity was made for demo books."""
    return isinstance(books_id, str) and len(books_id) == 36 and books_id[DEMO_ID_INDEX] == DEMO_ID_DIGIT


def write_birth(conn, *, demo: bool = False) -> None:
    """At the books' first init, on the caller's transaction: the engine's ownership mark, when the books carry
    no mark, and the identity, when they have none. Demo books get the identity of demo books and the demo mark
    with it, in the same transaction; books that already have an identity are left as they are."""
    if not conn.execute(select(owner.c.mark)).first():
        conn.execute(owner.insert().values(mark=OWNER_MARK))
    if conn.execute(select(books_identity.c.books_id)).first():  # written once, at the books' first init
        return
    conn.execute(books_identity.insert().values(id=1, books_id=new_books_id(demo=demo)))
    if demo and not conn.execute(select(owner.c.mark).where(owner.c.mark == DEMO_MARK)).first():
        conn.execute(owner.insert().values(mark=DEMO_MARK))


def demo_from_birth(conn) -> bool:
    """Whether these books were made as demo books: they carry the demo mark and an identity made for demo
    books. A mark added later does not make books demo books. No table, no row or another mark: False."""
    found = inspect(conn)
    if not found.has_table(OWNER_TABLE) or not found.has_table(IDENTITY_TABLE):
        return False
    if not conn.execute(select(owner.c.mark).where(owner.c.mark == DEMO_MARK)).first():
        return False
    return demo_identity(conn.execute(select(books_identity.c.books_id).where(books_identity.c.id == 1)).scalar())


class ForeignBooks(RuntimeError):
    """The database holds tables but no ownership mark from this engine."""


def refuse_foreign_books(engine: Engine) -> None:
    """Never open books this engine does not own: a database that already has
    tables must carry this engine's ownership mark. An empty database is fine
    (it becomes ours on create_all). This check does not depend on where the
    books live, so it also protects books nobody listed. A read, on a READ ONLY
    transaction."""
    with read_only(engine) as conn:
        names = set(inspect(conn).get_table_names())
        if not names:
            return
        if OWNER_TABLE in names and conn.execute(select(owner.c.mark).where(owner.c.mark == OWNER_MARK)).first():
            return
    engine.dispose()
    raise ForeignBooks(f"refusing to open {engine.url.render_as_string(hide_password=True)}: "
                       "it holds tables but no ownership mark from this engine")


READ_ONLY = "erpclaw_read_only"


def read_only(engine: Engine):
    """A connection for reading only: its transactions are READ ONLY."""
    return engine.connect().execution_options(**{READ_ONLY: True})


def _postgres_begin(conn) -> None:
    if conn.get_execution_options().get(READ_ONLY):
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")


def make_engine(url: str | None = None, *, create: bool = False) -> Engine:
    """An engine on the books at `url` (default: the runtime URL in ERPCLAW_DATABASE_URL).

    One URL scheme picks the edition. A SQLite file URL takes the SQLite
    path: the URL gate and the version check run first, then the pysqlite
    recipe, and a missing file refuses unless `create` says this caller
    makes books. Any other URL takes the PostgreSQL path, which refuses any
    URL that does not name a PostgreSQL database. Both paths refuse books
    this engine does not own."""
    if url is None:
        url = database_url()
    if dialect.is_sqlite_url(url):
        dialect.require_sqlite_url(url)
        dialect.require_sqlite_version()
        from sqlalchemy.engine import make_url

        dialect.require_books_file(Path(make_url(url).database), create=create)
        engine = create_engine(url, future=True, hide_parameters=True, poolclass=QueuePool)
        dialect.configure_sqlite_engine(engine)
        refuse_foreign_books(engine)
        return engine
    url = require_postgresql(url)
    engine = create_engine(url, future=True, hide_parameters=True)
    event.listen(engine, "begin", _postgres_begin)
    refuse_foreign_books(engine)
    return engine


def holds_tables(engine: Engine) -> bool:
    """Whether the database already holds any table."""
    with read_only(engine) as conn:
        return bool(inspect(conn).get_table_names())


def mark_demo(engine: Engine, mark: str = DEMO_MARK) -> None:
    with engine.begin() as conn:
        if not conn.execute(select(owner.c.mark).where(owner.c.mark == mark)).first():
            conn.execute(owner.insert().values(mark=mark))


def safe_url(url: str) -> str:
    """A URL fit to print: driver, host, port and database only; no user,
    password or query parameters (which can carry credentials)."""
    from sqlalchemy.engine import make_url

    u = make_url(url)
    return f"{u.drivername}://{u.host or ''}{':' + str(u.port) if u.port else ''}/{u.database or ''}"


def create_all(engine: Engine, *, demo: bool = False) -> None:
    """The books' schema, the ownership mark and the identity, each only if absent; with `demo`, new books are
    made as demo books."""
    # import for side effects: every module registers its tables on `metadata`
    from . import models  # noqa: F401
    from .plugins import load_plugins

    from .migrate import upgrade

    load_plugins()
    with engine.begin() as conn:
        dialect.advisory_lock(conn, SETUP_LOCK_KEY)  # one at a time; the file lock itself on SQLite
        upgrade(conn)  # core's tables; by migration on PostgreSQL, by the builder on SQLite
        write_birth(conn, demo=demo)


def books_id(conn) -> str:
    """The books' identity (a UUID), written once when they were initialised."""
    return conn.execute(select(books_identity.c.books_id).where(books_identity.c.id == 1)).scalar_one()
