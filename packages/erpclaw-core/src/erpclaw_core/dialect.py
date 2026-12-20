"""The SQLite edition's dialect differences, in one module.

Callers ask this module. They do not branch on the dialect themselves.
PostgreSQL keeps today's behaviour everywhere: no function here runs
on a PostgreSQL connection, and the schema builder only ever copies
tables. It never edits the shared metadata.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import uuid
from contextlib import contextmanager
import importlib.util
import re
import sqlite3
import stat
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from decimal import Decimal, localcontext

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, MetaData, Numeric,
                        PrimaryKeyConstraint, String, Table, UniqueConstraint, any_, cast, event, func, literal,
                        create_engine, literal_column, select, text, tuple_, update)
from sqlalchemy.dialects import sqlite as _sqlite_dialect
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.types import TypeDecorator

SQLITE_FILE_MESSAGE = "The SQLite edition needs a local file on this computer. Nothing was changed."
SQLITE_VERSION_MESSAGE = "These books need a newer SQLite library. Nothing was changed."
SQLITE_OLD_REVISION_MESSAGE = "These SQLite books cannot run an old upgrade step. Nothing was changed."
BUSY_MESSAGE = "The books are busy just now. Nothing was changed. Try again."
SINGLE_PERSON_MESSAGE = "This is a single-person edition. Only the owner can use these books."
NO_BOOKS_MESSAGE = "There is no books file at that address. Nothing was changed."
UNFINISHED_UPDATE_MESSAGE = ("An update of these books stopped part way. Run erpclaw-books-update to finish it. "
                             "Nothing was changed.")
BOOKS_IN_USE_MESSAGE = ("These books are open in another program, such as the books server. Stop it and run the "
                        "update again. Nothing was changed.")
LOG_NOT_EMPTIED_MESSAGE = ("The books file could not be written in full. Check the free space on this disk. "
                           "Nothing was changed.")

MINIMUM_SQLITE = (3, 35, 0)  # RETURNING and upsert need this version or newer.
READ_ONLY_OPTION = "erpclaw_read_only"  # the execution option db.read_only sets; the words must match db.py.
# Write transactions this process holds open, by books URL and holding
# thread. A begin by a holding thread that finds the lock taken begins
# plain (a reader nested in that thread's write); a begin by any other
# thread waits at BEGIN IMMEDIATE.
_WRITE_HOLDERS: dict[str, set[int]] = {}
_WRITE_HOLDERS_LOCK = threading.Lock()
DROPPED_CHECK_MARKERS = ("~", "!~", "strpos", "::", "btrim", "char_length")  # PG-only check text.
# Checks using these markers are translated for SQLite copies (see
# sqlite_check_sql); the markers name the shapes that translation covers.


class SqliteRefused(RuntimeError):
    """A SQLite books request this edition refuses before any write."""


def sqlite_version() -> str:
    """The SQLite library version. Tests stub this one function to fake an old library."""
    return sqlite3.sqlite_version


def _version_parts(value: str) -> tuple[int, ...]:
    parts = []
    for piece in str(value).split("."):
        digits = ""
        for char in piece:
            if not char.isdigit():
                break
            digits += char
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def require_sqlite_version() -> None:
    """Refuse an old SQLite library, with the plain words. Nothing is changed."""
    have = _version_parts(sqlite_version())
    want = MINIMUM_SQLITE
    if have[: len(want)] < want:
        raise SqliteRefused(SQLITE_VERSION_MESSAGE)


def is_sqlite_url(url: str | None) -> bool:
    """Whether the URL names the SQLite edition. One URL scheme picks the edition."""
    if not url:
        return False
    try:
        driver = make_url(url).drivername
    except ArgumentError:
        return False
    return driver == "sqlite" or driver.startswith("sqlite+")


def require_sqlite_url(url: str | None) -> str:
    """The one accepted form: an absolute local file path, sqlite:////abs/path.db.

    Every other form refuses before any table is made, with one sentence.
    The in-memory form never passes here. Tests use files only. An address
    with a query part refuses: it would name a file other than it reads.
    """
    parsed = None
    if url:
        try:
            parsed = make_url(url)
        except ArgumentError:
            parsed = None
    database = parsed.database if parsed is not None else None
    if (parsed is None or "?" in url or not (parsed.drivername == "sqlite" or parsed.drivername.startswith("sqlite+"))
            or parsed.host or not database or database == ":memory:" or not database.startswith("/")):
        raise SqliteRefused(SQLITE_FILE_MESSAGE)
    return url


class UtcDateTime(TypeDecorator):
    """Aware UTC datetimes as ISO text with the offset kept, read back aware.

    SQLite storage drops the offset on its own. Storing the offset keeps
    the moment, so stored values compare with common.now() with no error.
    A naive value is read as UTC. Every stored value stays UTC ISO text.
    """

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime):
            moment = value
        elif isinstance(value, date):
            moment = datetime(value.year, value.month, value.day)
        else:
            raise TypeError(f"expected a datetime, got {type(value).__name__}")
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat()

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        if isinstance(value, datetime):
            moment = value
        else:
            stored = str(value).strip()
            if stored.endswith(("Z", "z")):
                stored = stored[:-1] + "+00:00"
            moment = datetime.fromisoformat(stored)
        if moment.tzinfo is None:
            return moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)


def ensure_utc_datetime() -> None:
    """Cover every SQLite datetime column with UtcDateTime, in this process.

    The builder puts the decorator on its copied tables. Application
    queries use the shared tables, so the SQLite dialect itself must
    resolve DateTime columns to the decorator too. PostgreSQL columns
    keep DateTime(timezone=True) as today. The dialect class is shared
    per process, and one process serves one edition, so this is safe.
    """
    _sqlite_dialect.dialect.colspecs[DateTime] = UtcDateTime


def file_books_engine(path, *, create: bool = False):
    """An engine on the books file at `path`. It reads no books address: the caller names the file."""
    from .db import make_engine

    return make_engine("sqlite:///" + str(path), create=create)


def previous_books_path(live: Path) -> Path:
    """Where an update keeps the books it replaced: the whole file name, then .prev."""
    return live.with_name(live.name + ".prev")


def file_holds_tables(path: Path) -> bool:
    """Whether the books file at `path` holds any table. A file that cannot be read counts as holding some."""
    try:
        if path.stat().st_size == 0:
            return False
        raw = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            return raw.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone() is not None
        finally:
            raw.close()
    except FileNotFoundError:
        return False
    except sqlite3.Error:
        return True


def require_books_file(path: Path, *, create: bool) -> None:
    """Refuse to open a books file that is not there, and leave nothing behind.

    Only a caller that makes books passes `create`: the file is then made
    here, readable and writable by its owner only. A stopped update is
    named before anything, so no new books take the place of the kept ones.
    """
    if previous_books_path(path).exists() and not file_holds_tables(path):
        raise SqliteRefused(UNFINISHED_UPDATE_MESSAGE)
    if path.exists():
        if create and path.stat().st_size == 0:
            os.chmod(path, stat.S_IMODE(path.stat().st_mode) & 0o600)
        return
    if not create:
        raise SqliteRefused(NO_BOOKS_MESSAGE)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        raise SqliteRefused(SQLITE_FILE_MESSAGE) from None


def _inode(path: Path) -> tuple[int, int]:
    try:
        found = os.stat(path)
    except FileNotFoundError:
        raise SqliteRefused(NO_BOOKS_MESSAGE) from None
    return found.st_dev, found.st_ino


@contextmanager
def books_held_alone(path: Path):
    """An engine that holds the books file by itself until the block ends.

    It has one connection, in SQLite's exclusive locking mode. Opening it
    refuses when any other connection, of any process, has the file open,
    and no other connection can use the file while the block runs. The
    lock is on the file itself, so it holds through a rename.
    """
    engine = create_engine("sqlite:///" + str(path), future=True, hide_parameters=True, poolclass=StaticPool)
    configure_sqlite_engine(engine, alone=True)
    try:
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1 FROM sqlite_master LIMIT 1")
                conn.rollback()
        except Exception as error:
            words = str(error).lower()
            if "locked" in words or "busy" in words:
                raise SqliteRefused(BOOKS_IN_USE_MESSAGE) from None
            raise
        yield engine
    finally:
        engine.dispose()


def empty_write_ahead_log(engine) -> None:
    """Move every committed row from the log into the books file itself, or refuse.

    Closing the last connection does this too, but SQLite says nothing
    when it fails there. A caller that then drops the log or copies the
    file alone asks here first. A refusal leaves the rows in the log.
    """
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        try:
            busy, left, _moved = cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error:
            raise SqliteRefused(LOG_NOT_EMPTIED_MESSAGE) from None
        finally:
            cursor.close()
    finally:
        raw.close()
    if busy:
        raise SqliteRefused(BOOKS_IN_USE_MESSAGE)
    if left > 0:
        raise SqliteRefused(LOG_NOT_EMPTIED_MESSAGE)


def settle_books_file(engine) -> bool:
    """At an orderly stop: put every row into the books file and close it.

    PostgreSQL books need nothing here. Returns False when the log of a
    books file could not be emptied: its rows then stay safe in the log
    beside the file, and the next start reads them.
    """
    if not _is_sqlite(engine):
        return True
    try:
        empty_write_ahead_log(engine)
    except Exception:  # noqa: BLE001 - a stop never fails on this; the rows are in the log
        return False
    finally:
        engine.dispose()
    return True


def configure_sqlite_engine(engine, *, alone: bool = False):
    """The pysqlite recipe on one engine.

    The driver holds no transaction of its own, so SQLAlchemy controls
    transactions. A write transaction begins IMMEDIATE, so one writer
    holds the file lock from the start. A read-only transaction begins
    plain. Each pooled connection sets WAL, foreign keys on and a busy
    timeout. The caller pools with QueuePool, so threads never share
    one connection or mix transactions.

    A connection never makes a file. It reads at once, so it holds the
    file from the start, and refuses when the file was swapped under it
    while it opened. `alone` takes the file for this connection only.
    """
    ensure_utc_datetime()
    path = Path(str(engine.url.database))

    @event.listens_for(engine, "do_connect")
    def _on_do_connect(sa_dialect, connection_record, cargs, cparams):
        connection_record.record_info["erpclaw_inode"] = _inode(path)
        cargs[:] = [path.as_uri() + "?mode=rw"]
        cparams["uri"] = True

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, connection_record):
        dbapi_connection.isolation_level = None
        create_function = getattr(dbapi_connection, "create_function", None)
        if create_function is not None:
            create_function("regexp", 2, _regexp_function)
            create_function("erpclaw_decimal_compare", 2, _decimal_compare, deterministic=True)
            create_function("erpclaw_decimal_minus", 2, _decimal_minus, deterministic=True)
            create_function("num_nonnulls", -1, _num_nonnulls, deterministic=True)
        cursor = dbapi_connection.cursor()
        try:
            if alone:
                cursor.execute("PRAGMA busy_timeout=0")
                cursor.execute("PRAGMA locking_mode=EXCLUSIVE")
                cursor.fetchone()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.fetchone()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=0" if alone else "PRAGMA busy_timeout=5000")
            cursor.execute("SELECT 1 FROM sqlite_master LIMIT 1")
            cursor.fetchall()
        finally:
            cursor.close()
        if _inode(path) != connection_record.record_info.get("erpclaw_inode"):
            dbapi_connection.close()
            raise SqliteRefused(BUSY_MESSAGE)

    books_key = engine.url.render_as_string(hide_password=True)

    def _took_write(conn):
        ident = threading.get_ident()
        conn.info["immediate_writer"] = ident
        with _WRITE_HOLDERS_LOCK:
            _WRITE_HOLDERS.setdefault(books_key, set()).add(ident)

    def _released_write(conn):
        ident = conn.info.pop("immediate_writer", None)
        if ident is not None:
            with _WRITE_HOLDERS_LOCK:
                holders = _WRITE_HOLDERS.get(books_key)
                if holders is not None:
                    holders.discard(ident)
                    if not holders:
                        _WRITE_HOLDERS.pop(books_key, None)

    @event.listens_for(engine, "commit")
    def _on_commit(conn):
        _released_write(conn)

    @event.listens_for(engine, "rollback")
    def _on_rollback(conn):
        _released_write(conn)

    @event.listens_for(engine, "begin")
    def _on_begin(conn):
        if conn.get_execution_options().get(READ_ONLY_OPTION):
            conn.exec_driver_sql("PRAGMA query_only=ON")
            conn.exec_driver_sql("BEGIN")
            return
        conn.exec_driver_sql("PRAGMA query_only=OFF")
        # One writer holds the file lock from the start. When another
        # connection of this process already holds it (a reader opened
        # inside a write, as helpers do), waiting out the busy timeout
        # at BEGIN would stall and then refuse work that only reads so
        # far: begin plain instead, so reads proceed beside the writer.
        # When anyone else holds it, wait at BEGIN IMMEDIATE with the
        # busy timeout restored: a deferred begin that reads first
        # would take the busy-snapshot error at its first write, and
        # writers must queue behind the holder, never jump it.
        conn.exec_driver_sql("PRAGMA busy_timeout=0")
        try:
            try:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            except Exception as error:
                if "locked" not in str(error).lower() and "busy" not in str(error).lower():
                    raise
                with _WRITE_HOLDERS_LOCK:
                    ours = threading.get_ident() in _WRITE_HOLDERS.get(books_key, set())
                if ours:
                    conn.exec_driver_sql("BEGIN")
                else:
                    conn.exec_driver_sql("PRAGMA busy_timeout=5000")
                    try:
                        conn.exec_driver_sql("BEGIN IMMEDIATE")
                    except Exception:
                        conn.exec_driver_sql("BEGIN")  # held past the wait: read beside it for now
                    else:
                        _took_write(conn)
            else:
                _took_write(conn)
        finally:
            conn.exec_driver_sql("PRAGMA busy_timeout=5000")
        _start_change_counts(conn)

    @event.listens_for(engine, "reset")
    def _on_reset(dbapi_connection, connection_record, reset_state):
        # The next user of the pooled connection starts free to write.
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA query_only=OFF")
        finally:
            cursor.close()

    @event.listens_for(engine, "handle_error")
    def _on_error(context):
        # One busy mapping for every SQLite write: a locked file becomes the
        # busy refusal, never a raw driver error. Any other error stands.
        refusal = _busy_refusal(context)
        if refusal is not None:
            raise refusal from None
        return None

    return engine


def _busy_refusal(context):
    """The busy refusal for a locked-database error, or None for any other error.

    The refusal type is the one the door already catches. The import waits
    until call time, so this module never joins the import cycle at load.
    """
    original = getattr(context, "original_exception", None) or getattr(context, "exception", None)
    words = str(original).lower() if original is not None else ""
    if "database is locked" not in words and "database table is locked" not in words and "busy" not in words:
        return None
    from .common import Refusal

    return Refusal(BUSY_MESSAGE, "books_busy")


def _connection_of(holder):
    """The connection behind a context or a plain connection."""
    conn = getattr(holder, "conn", None)
    return conn if conn is not None else holder


def _is_sqlite(holder) -> bool:
    """Whether this connection serves the SQLite edition."""
    name = getattr(getattr(_connection_of(holder), "dialect", None), "name", None)
    return name == "sqlite"


def database_name(conn) -> str:
    """The books' database name on this connection.

    PostgreSQL answers its catalog name. SQLite has no catalog name, so
    the books file's stem names the books, as the file store expects.
    """
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        engine = getattr(holder, "engine", holder)
        return Path(str(engine.url.database)).stem
    return holder.exec_driver_sql("SELECT current_database()").scalar()


def server_identity(conn) -> str:
    """This books server's own identity, for either edition.

    PostgreSQL answers its system identifier, never a host name. On
    SQLite the identity is the books file's resolved path: one file is
    one books server, and the path tells two files apart.
    """
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        engine = getattr(holder, "engine", holder)
        return str(Path(str(engine.url.database)).resolve())
    return str(holder.exec_driver_sql("SELECT system_identifier FROM pg_control_system()").scalar())


def named_query(conn, sql: str, params: dict):
    """Run one statement written with `:name` parameters, on either edition."""
    return _connection_of(conn).execute(text(sql), params)


def is_sqlite(holder) -> bool:
    """Whether this holder (engine, connection or context) serves SQLite."""
    return _is_sqlite(holder)


def utc_today(conn):
    """Today in UTC as a column expression, for either edition.

    PostgreSQL answers from its clock with the day in UTC. SQLite
    answers with its date function. The words differ; the day is the
    same.
    """
    if _is_sqlite(conn):
        return literal_column("date('now')")
    return literal_column("(now() AT TIME ZONE 'UTC')::date")


def database_exists(conn, name) -> bool:
    """Whether the server has this database now, asked at decision time.

    PostgreSQL answers from its catalog. SQLite knows only the live
    books file's stem as a name, so only that stem counts as existing.
    """
    if name is None:
        return False
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        engine = getattr(holder, "engine", holder)
        database = engine.url.database
        return database is not None and Path(str(database)).stem == name
    return holder.exec_driver_sql("SELECT 1 FROM pg_database WHERE datname = %(n)s",
                                  {"n": name}).first() is not None


def user_table_names(conn) -> set[str]:
    """Every user table the books hold, by name, for either edition."""
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        return {row[0] for row in holder.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").all()}
    return set(holder.exec_driver_sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()").scalars().all())


def drop_user_objects(conn) -> None:
    """Drop every table, view and trigger function in these books, on the caller's transaction.

    PostgreSQL drops by catalog name, functions included. SQLite has
    no functions to drop; the reflected tables go in dependency order.
    """
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        present = MetaData()
        present.reflect(holder)
        present.drop_all(holder)
        holder.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        return
    tables = holder.exec_driver_sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()").scalars().all()
    if tables:
        quoted = ", ".join('"' + t.replace('"', '""') + '"' for t in tables)
        holder.exec_driver_sql(f"DROP TABLE {quoted} CASCADE")
    views = holder.exec_driver_sql(
        "SELECT viewname FROM pg_views WHERE schemaname = current_schema()").scalars().all()
    if views:
        quoted = ", ".join('"' + v.replace('"', '""') + '"' for v in views)
        holder.exec_driver_sql(f"DROP VIEW {quoted} CASCADE")
    holder.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    for name in holder.exec_driver_sql(
            "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = current_schema() AND p.proname LIKE 'erpclaw%%'").scalars().all():
        holder.exec_driver_sql(f'DROP FUNCTION IF EXISTS "{name.replace(chr(34), chr(34) * 2)}" CASCADE')


def hosted_consent_commit(conn, approval_id: str, company_id: str, route_digest: str) -> None:
    """Commit one hosted-model consent from its consumed approval, verifying the evidence first.

    PostgreSQL runs its `erpclaw_hosted_consent_commit` function, which
    re-reads the approval and its committed outcome, compares the route
    digest, withdraws the route's live consents and inserts the new
    one. SQLite has no such function, so the same steps run here on
    the caller's transaction, with the same refusals.
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        holder.execute(text("SELECT erpclaw_hosted_consent_commit(:approval_id, :company_id, :route_digest)"),
                       {"approval_id": approval_id, "company_id": company_id, "route_digest": route_digest})
        return
    from .models import approval, hosted_books_consent, operation_outcome

    grant = holder.execute(select(approval).where(approval.c.id == approval_id)).mappings().one_or_none()
    outcome = None
    if grant is not None:
        outcome = holder.execute(select(operation_outcome).where(
            operation_outcome.c.approval_id == grant["id"],
            operation_outcome.c.key == grant["operation_key"],
            operation_outcome.c.company_id == grant["company_id"],
            operation_outcome.c.status == "committed",
            operation_outcome.c.card_digest == grant["digest"])).first()
    if grant is None or grant["company_id"] != company_id or grant["status"] != "consumed" \
            or grant["contract"] != "consent_hosted_model" or outcome is None:
        raise ValueError("Hosted consent approval evidence is invalid.")
    args = json.loads(grant["args_json"])
    if args.get("route_digest") != route_digest:
        raise ValueError("Hosted consent route evidence is invalid.")
    holder.execute(update(hosted_books_consent).where(
        hosted_books_consent.c.company_id == grant["company_id"],
        hosted_books_consent.c.status == "live",
        hosted_books_consent.c.profile_name == args["profile_name"],
        hosted_books_consent.c.provider == args["provider"],
        hosted_books_consent.c.model_id == args["model_id"],
        hosted_books_consent.c.endpoint_host == args["endpoint_host"],
    ).values(status="withdrawn"))
    holder.execute(hosted_books_consent.insert().values(
        company_id=grant["company_id"], profile_name=args["profile_name"], provider=args["provider"],
        model_id=args["model_id"], endpoint_host=args["endpoint_host"], route_digest=args["route_digest"],
        route_version=args["route_version"], retention_version=args["retention_version"],
        wording_version=args["wording_version"], consented_at=grant["decided_at"],
        consented_by=grant["approved_by"], status="live", approval_id=grant["id"],
        operation_key=grant["operation_key"]))


def hosted_consent_withdraw(conn, approval_id: str) -> None:
    """Withdraw the one consent an approved withdrawal card read, verifying the evidence first.

    PostgreSQL runs its `erpclaw_hosted_consent_withdraw` function.
    SQLite has no such function, so the same checks and steps run
    here on the caller's transaction.
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        holder.execute(text("SELECT erpclaw_hosted_consent_withdraw(:approval_id)"), {"approval_id": approval_id})
        return
    from .common import now
    from .models import approval, audit_log, hosted_books_consent, operation_outcome, principal, principal_grant

    invalid = "Hosted consent withdrawal evidence is invalid."
    grant = holder.execute(select(approval).where(approval.c.id == approval_id)).mappings().one_or_none()
    if grant is None or grant["status"] != "consumed" or grant["contract"] != "withdraw_hosted_consent" \
            or grant["approved_by"] is None or holder.execute(select(operation_outcome.c.key).where(
                operation_outcome.c.approval_id == grant["id"],
                operation_outcome.c.key == grant["operation_key"],
                operation_outcome.c.company_id == grant["company_id"],
                operation_outcome.c.status == "committed",
                operation_outcome.c.card_digest == grant["digest"])).first() is None:
        raise ValueError(invalid)
    who = holder.execute(select(principal.c.name).where(
        principal.c.id == grant["approved_by"], principal.c.kind == "person", principal.c.disabled.is_(False),
        principal.c.grants_version == grant["approver_grants_version"])).scalar_one_or_none()
    rights = holder.execute(select(func.count(principal_grant.c.permission.distinct())).where(
        principal_grant.c.principal_id == grant["approved_by"],
        principal_grant.c.company_id == grant["company_id"],
        principal_grant.c.permission.in_(("approve", "post", "manage_secrets")))).scalar_one()
    read = json.loads(grant["read_set_json"])
    if who is None or rights != 3 or len(read) != 1 or read[0][0] != "approval":
        raise ValueError(invalid)
    args = json.loads(grant["args_json"])
    wanted = [hosted_books_consent.c.company_id == grant["company_id"], hosted_books_consent.c.status == "live",
              hosted_books_consent.c.approval_id == read[0][1],
              hosted_books_consent.c.provider == args.get("provider"),
              hosted_books_consent.c.model_id == args.get("model")]
    if args.get("consent_id") is not None:
        wanted.append(hosted_books_consent.c.approval_id == args["consent_id"])
    ended = holder.execute(update(hosted_books_consent).where(*wanted).values(status="withdrawn")
                           .returning(hosted_books_consent.c.operation_key)).scalars().all()
    if len(ended) != 1:
        raise ValueError(invalid)
    holder.execute(audit_log.insert().values(
        id=str(uuid.uuid4()), company_id=grant["company_id"], at=now(), actor=who,
        action="hosted_consent_withdrawn", document_type=None, document_id=ended[0],
        approval_id=grant["id"], detail='{"reason": "withdrawn"}'))


def restore_withdraw_consents(conn) -> None:
    """Withdraw every live hosted-model consent for a restore, one audit row each.

    PostgreSQL runs its `erpclaw_hosted_consent_restore_withdraw`
    function. SQLite has no such function, so the same steps run here
    on the caller's transaction (a restore staging connection).
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        holder.execute(text("SELECT erpclaw_hosted_consent_restore_withdraw()"))
        return
    from .common import now
    from .models import audit_log, hosted_books_consent

    live = holder.execute(select(hosted_books_consent.c.company_id, hosted_books_consent.c.operation_key)
                          .where(hosted_books_consent.c.status == "live")
                          .order_by(hosted_books_consent.c.company_id, hosted_books_consent.c.operation_key)).all()
    if not live:
        return
    holder.execute(update(hosted_books_consent).where(hosted_books_consent.c.status == "live")
                   .values(status="withdrawn"))
    for company_id, operation_key in live:
        holder.execute(audit_log.insert().values(
            id=str(uuid.uuid4()), company_id=company_id, at=now(), actor="restore",
            action="hosted_consent_withdrawn", document_type=None, document_id=operation_key,
            approval_id=None, detail='{"reason": "restore"}'))


@contextmanager
def independent_transaction(conn):
    """A transaction of its own on this connection's engine, committed when the block exits.

    PostgreSQL runs the block in a fresh transaction on a fresh
    connection, so its writes stand even when the caller's
    transaction later fails (a spent provider-call budget unit is
    kept). File books have one writer: a second transaction cannot
    commit beside the caller's open write, so on SQLite the block
    runs in the caller's transaction. Inside a read-only caller
    transaction the block may write, and commits on clean exit, so
    the spend stands as it would on PostgreSQL; a failed block rolls
    back. Inside a write transaction the caller's own commit carries
    it, and on failure it rolls back with the rest: there a spent
    unit is not kept.
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        with holder.engine.begin() as inner:
            yield inner
        return
    if not holder.get_execution_options().get(READ_ONLY_OPTION):
        yield holder
        return
    holder.exec_driver_sql("PRAGMA query_only=OFF")  # for this block only: the next begin sets it again
    try:
        yield holder
    except BaseException:
        holder.rollback()
        raise
    holder.commit()


def take_over_payable(conn, company_id: str, payable_id: str, supplier_id: str,
                      outstanding: str, bill_number: str) -> int:
    """Point one open receipt payable at its bill number; how many rows moved.

    PostgreSQL runs its `erpclaw_takeover_payable` writer, which moves
    only the source number when the item still matches the receipt's
    open shape for this supplier, total and `GR-` number. SQLite runs
    the same conditional update here; no other column is set.
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        return holder.execute(text(
            "SELECT erpclaw_takeover_payable(:company_id, :payable_id, :supplier_id, :outstanding, :bill_number)"),
            {"company_id": company_id, "payable_id": payable_id, "supplier_id": supplier_id,
             "outstanding": outstanding, "bill_number": bill_number}).scalar_one()
    from .payable_tables import supplier_payable

    result = holder.execute(update(supplier_payable).where(
        supplier_payable.c.company_id == company_id,
        supplier_payable.c.id == payable_id,
        supplier_payable.c.supplier_id == supplier_id,
        supplier_payable.c.source_type == "stock_goods_received",
        supplier_payable.c.status == "open",
        supplier_payable.c.outstanding == Decimal(outstanding),
        supplier_payable.c.source_number.like("GR-%"),
    ).values(source_number=bill_number))
    return result.rowcount or 0


def books_identity(conn):
    """The books' stable identity, for either edition.

    PostgreSQL answers the database's oid in its catalog. SQLite has no
    oid, so the identity is a hash of the books file's resolved path:
    one file keeps one identity, and a copy elsewhere is other books.
    """
    holder = _connection_of(conn)
    if _is_sqlite(holder):
        return hashlib.sha256(server_identity(holder).encode("utf-8")).hexdigest()[:32]
    return holder.exec_driver_sql(
        "SELECT oid FROM pg_database WHERE datname = current_database()").scalar()


def counts_are_tracked(conn) -> bool:
    """Whether row changes in this transaction can be counted per table.

    PostgreSQL counts when its track_counts setting is on. SQLite counts
    with triggers on the connection (see transaction_change_counts).
    """
    if _is_sqlite(conn):
        return True
    counts = _connection_of(conn).execute(text("SHOW track_counts")).scalar()
    return str(counts).strip().lower() not in ("off", "false", "0", "no")


_COUNTING = "erpclaw_counting"  # this connection carries the counting triggers
_CHANGED_AT_BEGIN = "erpclaw_changes_at_begin"
_UNCOUNTED = "erpclaw_uncounted"
_SCHEMA_AT_FIRST_COUNT = "erpclaw_schema_version"


def _start_change_counts(conn) -> None:
    """Forget what the connection's counters saw: a write transaction begins."""
    conn.info.pop(_UNCOUNTED, None)
    conn.info.pop(_SCHEMA_AT_FIRST_COUNT, None)
    conn.info[_CHANGED_AT_BEGIN] = conn.connection.dbapi_connection.total_changes
    if conn.info.get(_COUNTING) and conn.exec_driver_sql(
            "SELECT 1 FROM temp.sqlite_master WHERE name = 'erpclaw_change_count'").first():
        conn.exec_driver_sql("DELETE FROM temp.erpclaw_change_count")
        conn.info[_CHANGED_AT_BEGIN] = conn.connection.dbapi_connection.total_changes


def _install_change_counters(conn) -> None:
    """Temporary triggers that note every row a statement inserts, updates or deletes.

    The database itself fires them, so the count does not depend on how a
    statement is spelled. They live on this connection only, and their
    notes roll back with the transaction.
    """
    have = set(conn.exec_driver_sql("SELECT name FROM temp.sqlite_master").scalars())
    begun = conn.info.get(_CHANGED_AT_BEGIN)
    if "erpclaw_change_count" not in have:
        written = conn.connection.dbapi_connection.total_changes - (begun or 0)
        if begun is not None and written:
            conn.info[_UNCOUNTED] = written  # rows changed before anything counted them
        conn.exec_driver_sql("CREATE TEMP TABLE erpclaw_change_count (tbl TEXT NOT NULL, op INTEGER NOT NULL)")
    for table in conn.exec_driver_sql(
            "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite~_%' ESCAPE '~'"
    ).scalars().all():
        identifier, literal_name = table.replace('"', '""'), table.replace("'", "''")
        for op, word in enumerate(("INSERT", "UPDATE", "DELETE")):
            name = f"erpclaw_count_{op}_{table}"
            if name not in have:
                conn.exec_driver_sql(
                    f'CREATE TEMP TRIGGER "{name.replace(chr(34), chr(34) * 2)}" AFTER {word} ON main."{identifier}" '
                    f"BEGIN INSERT INTO erpclaw_change_count (tbl, op) VALUES ('{literal_name}', {op}); END")
    conn.info[_COUNTING] = True


def transaction_change_counts(conn) -> dict[str, tuple[int, int, int]]:
    """Per-table rows this transaction has inserted, updated and deleted, now.

    PostgreSQL answers from its per-transaction statistics. SQLite counts
    with temporary triggers, installed by the first call on a connection:
    take that call at the start of the transaction. Rows changed before
    any counter stood, and a changed schema, show as entries of their
    own, so a change nothing can name is never taken for no change.
    """
    holder = _connection_of(conn)
    if not _is_sqlite(holder):
        rows = holder.execute(text(
            "SELECT relname, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_xact_user_tables")).all()
        return {relname: (ins or 0, upd or 0, deleted or 0) for relname, ins, upd, deleted in rows}
    _install_change_counters(holder)
    counts: dict[str, list[int]] = {}
    for table, op, number in holder.exec_driver_sql(
            "SELECT tbl, op, count(*) FROM temp.erpclaw_change_count GROUP BY tbl, op").all():
        counts.setdefault(table, [0, 0, 0])[op] = number
    if holder.info.get(_UNCOUNTED):
        counts["(uncounted rows)"] = [holder.info[_UNCOUNTED], 0, 0]
    version = holder.exec_driver_sql("PRAGMA main.schema_version").scalar()
    changed = version - holder.info.setdefault(_SCHEMA_AT_FIRST_COUNT, version)
    if changed:
        counts["sqlite_schema"] = [0, changed, 0]
    return {table: tuple(found) for table, found in counts.items()}


def reflected_encode_type(conn, table_name, column_name, reflected_type):
    """The type that encodes one reflected value, for either edition.

    PostgreSQL reflection keeps its catalog types, and they encode.
    A reflected SQLite datetime reads back as text under a plain text
    type, because the builder stores UTC text. The shared column
    carries the real type, so it encodes the moment there.
    """
    if not _is_sqlite(conn):
        return reflected_type
    from .db import metadata

    shared = metadata.tables.get(table_name)
    if shared is not None and column_name in shared.c:
        return shared.c[column_name].type
    return reflected_type


def second_person(holder, name) -> bool:
    """True when `name` is not the owner on SQLite books. The one-person rule.

    The owner is the principal named owner. Every other name on SQLite
    is a second person, whether or not a row exists yet. PostgreSQL
    books have no second-person rule, so this is False there.
    """
    if not _is_sqlite(holder):
        return False
    from .principals import OWNER

    return (name or "").strip() != OWNER


def refuse_if_second_person(holder, name) -> None:
    """Refuse a second person on SQLite books, with the single-person words.

    The first wall: creation and secret minting refuse here. The check
    runs before any name lookup, so a name with no row refuses with
    these words too, never with a missing-principal message.
    """
    if second_person(holder, name):
        from .common import Refusal

        raise Refusal(SINGLE_PERSON_MESSAGE, "single_person")


def _chunks(holder, values, size):
    """The values in slices a query can carry: one slice on PostgreSQL.

    SQLite binds at most a few tens of thousands of variables in one
    statement, so a long IN list is read in slices of `size` and the
    caller merges the rows. PostgreSQL takes the whole list at once,
    as today.
    """
    items = list(values)
    if not _is_sqlite(holder) or len(items) <= size:
        yield items
        return
    for start in range(0, len(items), size):
        yield items[start:start + size]


_IN_SIZE = 9000  # values in one IN list on SQLite, well under its bound-variable limit


def id_filters(holder, column, ids) -> list:
    """The where clauses that select the rows whose `column` is one of `ids`, one query per clause.

    PostgreSQL gets one clause, the ids in one array parameter. SQLite
    gets one IN list per slice, and the caller merges the rows.
    """
    if not _is_sqlite(holder):
        return [column == any_(literal(ids, type_=ARRAY(String)))]
    return [column.in_(chunk) for chunk in _chunks(holder, ids, _IN_SIZE)]


def pair_filters(holder, first, second, pairs) -> list:
    """The where clauses that select the rows whose two columns form one of `pairs`, one query per clause.

    PostgreSQL unnests two arrays together, so each first value stays
    paired with its second. SQLite gets one tuple list per slice.
    """
    if not _is_sqlite(holder):
        firsts, seconds = zip(*pairs)
        requested = func.unnest(literal(firsts, type_=ARRAY(String)), literal(seconds, type_=ARRAY(String))
                                ).table_valued(first.name, second.name).render_derived()
        return [tuple_(first, second).in_(select(requested))]
    return [tuple_(first, second).in_(chunk) for chunk in _chunks(holder, pairs, _IN_SIZE)]


def starts_with(holder, column, prefix: str):
    """Whether the text starts with `prefix`, case included. The prefix holds no LIKE wildcard.

    PostgreSQL uses LIKE, which keeps case. SQLite's LIKE folds ASCII
    case, so it compares the first characters instead.
    """
    if not _is_sqlite(holder):
        return column.like(f"{prefix}%")
    return func.substr(column, 1, len(prefix)) == prefix


def summed(holder, query, keys, amounts):
    """`query` selecting `keys` and `amounts`, for a caller that adds the rows of each key.

    PostgreSQL adds in its exact numeric type and returns one row per
    key. SQLite would turn decimal text into a float, so it returns
    every row and the caller's Decimal additions are the sum.
    """
    if not _is_sqlite(holder):
        return query.with_only_columns(*keys, *(func.sum(cast(amount, Numeric)) for amount in amounts)).group_by(*keys)
    return query.with_only_columns(*keys, *amounts)


def decimal_total(holder, query, amount):
    """The exact total of `amount` over `query`'s rows, or None when there are none.

    PostgreSQL adds in its numeric type. SQLite reads every row and
    adds the Decimal values, never through a float.
    """
    conn = _connection_of(holder)
    if not _is_sqlite(holder):
        return conn.scalar(query.with_only_columns(func.sum(cast(amount, Numeric))))
    values = [Decimal(value) for value in conn.execute(query.with_only_columns(amount)).scalars() if value is not None]
    with localcontext(prec=100):
        return sum(values, Decimal(0)) if values else None


def rows_summed_by(holder, query, group, amount, label: str) -> list:
    """The rows of `query`, one for each `group`, with the exact total of `amount` as `label`.

    PostgreSQL adds in its exact numeric type. SQLite reads every row and
    adds the Decimal values. A group with no amount has None.
    """
    conn = _connection_of(holder)
    if not _is_sqlite(holder):
        return conn.execute(query.add_columns(func.sum(cast(amount, Numeric)).label(label)).group_by(group)).all()
    rows: dict = {}
    for row in conn.execute(query.add_columns(group.label("_group"), amount.label(label))).mappings():
        found = rows.setdefault(row["_group"], {**row, label: None})
        if row[label] is not None:
            found[label] = (found[label] or Decimal(0)) + Decimal(str(row[label]))
    return [SimpleNamespace(**found) for found in rows.values()]


def json_text_is(holder, column, key: str, value: str):
    """Whether the JSON object in the text column holds `value` under `key`.

    Neither edition builds a JSON path from the key: both pass it as a
    parameter.
    """
    if not _is_sqlite(holder):
        return cast(column, JSONB)[key].astext == value
    pairs = func.json_each(column).table_valued("key", "value")
    return select(pairs.c.key).where(pairs.c.key == key, pairs.c.value == value).exists()


def json_holds_value(holder, column, value: str):
    """Whether the JSON object in the text column holds `value` under any key."""
    if not _is_sqlite(holder):
        pairs = func.jsonb_each_text(cast(column, JSONB)).table_valued("key", "value")
        return select(pairs.c.value).where(pairs.c.value == value).exists()
    pairs = func.json_each(column).table_valued("value")
    return select(pairs.c.value).where(pairs.c.value == value).exists()


def json_text_in(holder, column, key: str, values):
    """Whether the JSON object in the text column holds one of `values` under `key`."""
    if not _is_sqlite(holder):
        return cast(column, JSONB)[key].astext.in_(values)
    pairs = func.json_each(column).table_valued("key", "value")
    wanted = func.json_each(json.dumps(list(values))).table_valued("value")  # one parameter, however many values
    return select(pairs.c.key).where(pairs.c.key == key, pairs.c.value.in_(select(wanted.c.value))).exists()


def reads_checked(sa_dialect) -> bool:
    """Whether decimal text is checked for its plain form as it is read.

    File books have no database CHECK on that form, so they check on
    read. PostgreSQL books hold the CHECK and read as before.
    """
    return getattr(sa_dialect, "name", None) == "sqlite"


def for_update(holder, query):
    """The query with a row lock on PostgreSQL, plain on SQLite.

    SQLite has no row locks. One writer holds the file lock instead, so
    the plain query keeps the same safety. PostgreSQL gets today's lock.
    """
    if _is_sqlite(holder):
        return query
    return query.with_for_update()


def for_share(holder, query):
    """The query with a shared row lock on PostgreSQL, plain on SQLite."""
    if _is_sqlite(holder):
        return query
    return query.with_for_update(read=True)


def byte_order_columns(table):
    """Order expressions that sort by UTF-8 bytes, name then id.

    PostgreSQL spells the byte order with its UTF-8 conversion. A
    caller that sorts in Python never asks for these. PostgreSQL
    keeps today's ordering through them.
    """
    return (func.convert_to(table.c.name, "UTF8"), func.convert_to(table.c.id, "UTF8"))


def advisory_lock(conn, key, lock_class=None) -> None:
    """Take the transaction advisory lock on PostgreSQL. Nothing on SQLite.

    One key takes the one-key form, as the books-update and setup sites
    spell it. A class and a key take the two-key form, as the file-bytes
    and feedback sites spell it. SQLite writers serialise on the file
    lock, so the same guarantee holds with no statement.
    """
    if _is_sqlite(conn):
        return
    if lock_class is None:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
    else:
        conn.execute(text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": lock_class, "k": key})


def named_lock(conn, lock_class: int, name: str, *, exclusive: bool) -> None:
    """Take a transaction advisory lock on a name, shared or exclusive, on PostgreSQL. Nothing on SQLite.

    File books have one writer, so a write that holds the file lock already excludes the others.
    """
    if _is_sqlite(conn):
        return
    lock = func.pg_advisory_xact_lock if exclusive else func.pg_advisory_xact_lock_shared
    conn.execute(select(lock(lock_class, func.hashtext(name))))


def consent_lock(conn) -> None:
    """Take the one consent lock on PostgreSQL, the key spelled into the statement. Nothing on SQLite."""
    if _is_sqlite(conn):
        return
    conn.exec_driver_sql("SELECT pg_advisory_xact_lock(1919511099)")


def can_withdraw_consent(conn) -> bool:
    """Whether these books can apply a consent withdrawal.

    PostgreSQL books need the withdrawal function from their upgrade. SQLite runs the steps here.
    """
    if _is_sqlite(conn):
        return True
    return conn.exec_driver_sql(
        "SELECT to_regprocedure('public.erpclaw_hosted_consent_withdraw(text)') IS NOT NULL").scalar_one()


def read_committed_isolation(conn) -> None:
    """READ COMMITTED for this transaction on PostgreSQL. Nothing on SQLite.

    SQLite has no isolation-level statement. Its one writer needs none.
    """
    if _is_sqlite(conn):
        return
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")


def _constraint_columns(table, name) -> list[str]:
    """The column names of one named unique rule of `table`.

    A unique constraint gives its columns. A unique index gives its
    columns too. No rule with that name is a fault in code.
    """
    for constraint in table.constraints:
        if constraint.name == name:
            return [column.name for column in constraint.columns]
    for index in table.indexes:
        if index.name == name and index.unique:
            return [column.name for column in index.columns]
    raise ArgumentError(f"no unique rule named {name!r} on table {table.name!r}")


def _coalesced(column) -> str:
    """The text a file copy's unique index holds for one column of a NULLS NOT DISTINCT rule."""
    return f"coalesce({column.name}, '')" if column.nullable else column.name


def _sqlite_target(table, elements) -> dict:
    """The upsert arbiter of a file copy for the unique rule over `elements`.

    A rule that reads NULLs as equal is an expression index in the copy,
    so the arbiter spells the same expressions and the same predicate.
    """
    names = [getattr(element, "name", element) for element in elements]
    for rule in [*table.indexes, *table.constraints]:
        if (rule.dialect_options["postgresql"].get("nulls_not_distinct")
                and [column.name for column in rule.columns] == names):
            found = {"index_elements": [literal_column(_coalesced(column)) if column.nullable else column.name
                                        for column in rule.columns]}
            where = rule.dialect_options["postgresql"].get("where") if isinstance(rule, Index) else None
            if where is not None:
                found["index_where"] = text(str(where))
            return found
    return {}


def insert_on_conflict_do_nothing(holder, table, *, constraint=None, index_elements=None, index_where=None):
    """An insert that does nothing on conflict, for this edition.

    PostgreSQL keeps today's arbiter: a named constraint, or index
    columns, or any unique rule when neither is given. SQLite has no
    named-constraint arbiter, so a named rule becomes its column list
    there. Same rule, same rows. The caller chains values() and
    returning() as today.
    """
    if _is_sqlite(holder):
        if constraint is not None:
            index_elements = _constraint_columns(table, constraint)
        kwargs = {}
        if index_elements is not None:
            kwargs["index_elements"] = index_elements
        if index_where is not None:
            kwargs["index_where"] = index_where
        if index_elements is not None:
            kwargs.update(_sqlite_target(table, index_elements))
        return _sqlite_insert(table).on_conflict_do_nothing(**kwargs)
    kwargs = {}
    if index_elements is not None:
        kwargs["index_elements"] = index_elements
    if constraint is not None:
        kwargs["constraint"] = constraint
    if index_where is not None:
        kwargs["index_where"] = index_where
    return _pg_insert(table).on_conflict_do_nothing(**kwargs)


def _num_nonnulls(*values) -> int:
    """How many of the values are not NULL, as PostgreSQL counts them; table checks use it."""
    return sum(value is not None for value in values)


def _regexp_function(pattern, value):
    """SQLite's REGEXP operator: a search, as PostgreSQL's ~ spells it.

    A NULL on either side stays NULL, so a CHECK over a NULL column
    passes unknown, exactly as on PostgreSQL. The patterns the books
    carry are the simple shapes Python's re reads the same way.
    """
    if pattern is None or value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    return 1 if re.search(pattern, value) else 0


_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")


def _decimal_compare(left, right):
    """-1, 0 or 1 for two decimal texts, compared exactly; NULL when either is NULL, as a CHECK needs."""
    if left is None or right is None:
        return None
    a, b = Decimal(str(left)), Decimal(str(right))
    return (a > b) - (a < b)


def _decimal_minus(left, right):
    """The exact difference of two decimal texts, as text; NULL when either is NULL."""
    if left is None or right is None:
        return None
    return format(Decimal(str(left)) - Decimal(str(right)), "f")


_NUMERIC_COMPARISON = re.compile(
    r"\b(\w+)::numeric\s*(<=|>=|<>|=|<|>)\s*(?:(\w+)::numeric(?:\s*-\s*(\w+)::numeric)?|(-?\d+(?:\.\d+)?))",
    re.IGNORECASE)


def _exact_comparison(match) -> str:
    left, operator, right, subtracted, number = match.groups()
    if number is not None:
        right = f"'{number}'"
    elif subtracted is not None:
        right = f"erpclaw_decimal_minus({right}, {subtracted})"
    return f"erpclaw_decimal_compare({left}, {right}) {operator} 0"


def sqlite_check_sql(sqltext) -> str | None:
    """The CHECK text for a SQLite copy, or None when it drops.

    The books' checks spell PostgreSQL: the ~ and !~ operators,
    strpos, ::numeric casts, btrim, char_length and the word false.
    Each has a SQLite spelling with the same meaning (REGEXP through
    the function above, instr, trim, length, 0, and for a numeric
    comparison a function that compares the decimal texts exactly), so the copy
    carries the check instead of dropping it. String literals never
    rewrite. Text still PostgreSQL after rewriting drops, as before.
    """
    stored = str(sqltext)
    literals = iter(_STRING_LITERAL.findall(stored))

    def rewrite(segment: str) -> str:
        segment = re.sub(r"([A-Za-z_][A-Za-z0-9_]*)::json\s+IS\s+NOT\s+NULL",
                         r"json_valid(\1)", segment, flags=re.IGNORECASE)
        segment = _NUMERIC_COMPARISON.sub(_exact_comparison, segment)
        segment = re.sub(r"([A-Za-z_][A-Za-z0-9_]*)::numeric\b",
                         r"CAST(\1 AS NUMERIC)", segment, flags=re.IGNORECASE)
        segment = segment.replace("!~", " NOT REGEXP ")
        segment = segment.replace("~", " REGEXP ")
        segment = re.sub(r"\bstrpos\s*\(", "instr(", segment, flags=re.IGNORECASE)
        segment = re.sub(r"\bchar_length\s*\(", "length(", segment, flags=re.IGNORECASE)
        segment = re.sub(r"\bbtrim\s*\(", "trim(", segment, flags=re.IGNORECASE)
        segment = re.sub(r"\bfalse\b", "0", segment, flags=re.IGNORECASE)
        segment = re.sub(r"\btrue\b", "1", segment, flags=re.IGNORECASE)
        return segment

    translated = "".join(
        rewrite(segment) + next(literals, "") for segment in _STRING_LITERAL.split(stored))
    outside = "".join(_STRING_LITERAL.split(translated))
    if any(marker in outside for marker in DROPPED_CHECK_MARKERS):
        return None
    return translated


def _is_dropped_check(sqltext) -> bool:
    """Whether a CHECK cannot be carried to a SQLite copy."""
    return sqlite_check_sql(sqltext) is None


def _server_default_for(column) -> object:
    """The copied server default. Boolean false and true become 0 and 1."""
    if column.server_default is None:
        return None
    arg = column.server_default.arg
    if isinstance(column.type, Boolean):
        raw = arg.text if isinstance(arg, TextClause) else str(arg)
        word = raw.strip().strip("'\"").lower()
        if word == "false":
            return text("0")
        if word == "true":
            return text("1")
        return text(raw.strip())
    if isinstance(arg, TextClause):
        return text(arg.text)
    return arg


def _copy_column(column) -> Column:
    """One copied column. Datetimes take the UTC decorator. Python-side
    defaults do not copy: copies serve DDL only, queries use the originals."""
    new_type = UtcDateTime() if isinstance(column.type, DateTime) else copy.copy(column.type)
    return Column(column.name, new_type, primary_key=column.primary_key, nullable=column.nullable,
                  autoincrement=column.autoincrement, server_default=_server_default_for(column),
                  comment=column.comment, info=dict(column.info))


def _copy_table(table, new_metadata: MetaData) -> Table:
    """A copy of one table in new metadata. Checks are translated.

    Portable checks stay as written; PostgreSQL-spelled checks enter
    in their SQLite spelling (sqlite_check_sql). Foreign keys,
    uniques and the primary key stay. A NULLS NOT DISTINCT unique
    enters as an expression index coalescing each nullable column
    to '', which refuses the same duplicate rows.
    Partial indexes move their PostgreSQL text to sqlite_where. The
    source table is never touched.
    """
    constraints = []
    nulls_not_distinct = []
    for constraint in table.constraints:
        if isinstance(constraint, PrimaryKeyConstraint):
            continue  # the column flags carry the primary key.
        if isinstance(constraint, ForeignKeyConstraint):
            constraints.append(ForeignKeyConstraint(
                [element.parent.name for element in constraint.elements],
                [element.target_fullname for element in constraint.elements],
                name=constraint.name, ondelete=constraint.ondelete, onupdate=constraint.onupdate,
                deferrable=constraint.deferrable, initially=constraint.initially))
        elif isinstance(constraint, UniqueConstraint):
            if constraint.dialect_options.get("postgresql", {}).get("nulls_not_distinct"):
                nulls_not_distinct.append(
                    (constraint.name, [col.name for col in constraint.columns]))
                continue
            constraints.append(UniqueConstraint(
                *[col.name for col in constraint.columns], name=constraint.name,
                deferrable=constraint.deferrable, initially=constraint.initially))
        elif isinstance(constraint, CheckConstraint):
            translated = sqlite_check_sql(constraint.sqltext)
            if translated is not None:
                constraints.append(CheckConstraint(text(translated), name=constraint.name))
    copied = Table(table.name, new_metadata, *[_copy_column(col) for col in table.columns],
                   *constraints, info=dict(table.info))
    for index in table.indexes:
        pg = index.dialect_options["postgresql"]
        where = pg.get("where")
        options = {"unique": index.unique}
        if where is not None:
            options["sqlite_where"] = text(str(where))
        columns = [copied.c[col.name] for col in index.columns]
        if index.unique and pg.get("nulls_not_distinct"):
            columns = [func.coalesce(col, literal_column("''")) if col.nullable else col for col in columns]
        Index(index.name, *columns, **options)
    for name, columns in nulls_not_distinct:
        Index(name, *[func.coalesce(copied.c[col], literal_column("''")) if copied.c[col].nullable
                      else copied.c[col] for col in columns], unique=True)
    return copied


def _stamp_heads(conn, heads) -> None:
    """alembic_version rows for these heads, as PostgreSQL books carry them."""
    conn.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
    for head in heads:
        present = conn.execute(text("SELECT version_num FROM alembic_version WHERE version_num = :v"),
                               {"v": head}).first()
        if present is None:
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": head})


def _resolve_heads(tables, heads) -> list[str]:
    """The head ids to stamp. An explicit list wins. Otherwise each
    owner's head: core's head, or the plugin's branch head."""
    if heads is not None:
        return list(heads)
    owners = []
    for table in tables:
        owner = table.info.get("owner")
        if owner is not None and owner not in owners:
            owners.append(owner)
    resolved = []
    for owner in owners:
        if owner == "core":
            from .migrate import core_head

            resolved.append(core_head())
        else:
            from .migrate import branch_scripts
            from .plugins import REGISTRY, load_plugins

            load_plugins()
            plugin = REGISTRY.plugins[owner]
            heads_in_branch = [script.revision for script in branch_scripts(plugin.migrations)
                               if script.is_head]
            resolved.extend(heads_in_branch)
    return resolved


def create_sqlite_schema(conn, tables, heads=None) -> None:
    """Build the head shape of `tables` on a SQLite connection, from copies.

    The caller filters by owner: core builds core tables only, a plugin
    build stamps that plugin's head only. Copies of every table in the
    shared metadata resolve foreign keys. Only the asked tables are
    created, in dependency order. Head stamps land in alembic_version.
    Seeds do not belong here. The caller writes them, as migrations do
    on PostgreSQL.
    """
    ensure_utc_datetime()
    wanted = {table.name for table in tables}
    if tables:
        source = tables[0].metadata
        copies = MetaData()
        needed, queue = set(), [name for name in wanted if name in source.tables]
        while queue:  # the asked tables and every table their foreign keys reach
            name = queue.pop()
            if name not in needed:
                needed.add(name)
                queue.extend(key.target_fullname.rsplit(".", 1)[0] for key in source.tables[name].foreign_keys)
        copied = {table.name: _copy_table(table, copies) for table in source.tables.values()
                  if table.name in needed}
        for table in copies.sorted_tables:
            if table.name in wanted:
                copied[table.name].create(conn, checkfirst=True)
    _stamp_heads(conn, _resolve_heads(tables, heads))


def _currency_seed_rows() -> list[dict]:
    """The currency rows fresh books hold at the core head.

    Revisions walk newest first. The first revision that carries a
    CURRENCIES list holds the head state: later revisions that change
    no currency row carry no list, and the revision that sets the
    rows carries the full list new books get. A revision that changes
    currency rows must carry that full list. Anything else is loud.
    """
    from .migrate import CORE_VERSIONS, branch_scripts

    for script in branch_scripts(CORE_VERSIONS):
        spec = importlib.util.spec_from_file_location(f"_erpclaw_currency_seed_{script.revision}",
                                                      script.path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if hasattr(module, "CURRENCIES"):
            return [{"code": code, "name": name, "minor_units": units}
                    for code, name, units in module.CURRENCIES]
    raise RuntimeError("currency seed: no core revision carries a CURRENCIES list")


def seed_currency_rows(conn) -> None:
    """Insert any missing head currency rows. Fresh books get them all.

    Called by the SQLite upgrade branch, where PostgreSQL migrations
    insert these rows during their own upgrade. Exact rows, no float.
    """
    from sqlalchemy import inspect as sa_inspect

    if not sa_inspect(conn).has_table("currency"):
        return
    from .db import metadata

    currency = metadata.tables["currency"]
    have = set(conn.execute(text("SELECT code FROM currency")).scalars())
    missing = [row for row in _currency_seed_rows() if row["code"] not in have]
    if missing:
        conn.execute(currency.insert(), missing)


def seed_core_roles(conn) -> None:
    """Insert any missing core account-role rows. Fresh books get them all.

    PostgreSQL migrations seed these rows. The chart's account types
    name them, and a foreign key refuses an unseeded type. Plugin
    roles are not seeded here: the install record writes them, as
    `plugins._record_roles` does on both editions.
    """
    from sqlalchemy import inspect as sa_inspect

    if not sa_inspect(conn).has_table("account_role"):
        return
    from .core_declarations import ACCOUNT_ROLES
    from .db import metadata

    roles = metadata.tables["account_role"]
    have = set(conn.execute(text("SELECT name FROM account_role")).scalars())
    missing = [{"name": decl.name, "root_type": decl.root, "normal_side": decl.side, "owner": "core"}
               for decl in ACCOUNT_ROLES if decl.name not in have]
    if missing:
        conn.execute(roles.insert(), missing)
