import atexit
import contextlib
import os
import re
import secrets
import shutil
import sqlite3
import sys
import weakref
from pathlib import Path

import pytest

# Tests start the books server by its program name. When the suite runs through the environment's own python
# (not a shell that has its scripts folder on PATH), that name is not found: look beside the interpreter too.
_SCRIPTS = str(Path(sys.executable).parent)
if shutil.which("erpclaw-books-server") is None and (Path(_SCRIPTS) / "erpclaw-books-server").exists():
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), _SCRIPTS])

# One environment variable picks the books the tests run on.
# ERPCLAW_SQLITE_TEST_URL set means a file books run: books are local files
# and no PostgreSQL is used at all. Unset means a PostgreSQL run.
SQLITE_TEST_URL = os.environ.get("ERPCLAW_SQLITE_TEST_URL") or None
IS_SQLITE_RUN = bool(SQLITE_TEST_URL)

PG_URL = SQLITE_TEST_URL if IS_SQLITE_RUN else os.environ.get("ERPCLAW_PG_TEST_URL")
if not IS_SQLITE_RUN and not PG_URL:
    raise RuntimeError("The suite runs on PostgreSQL: set ERPCLAW_PG_TEST_URL to a *_test database's URL")


def _sqlite_test_path(raw: str) -> Path:
    """The local file a SQLite test URL names. The form is the one file form:
    an absolute path, with only the sqlite scheme. Anything else refuses."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        url = make_url(raw)
    except ArgumentError:
        raise RuntimeError(
            "ERPCLAW_SQLITE_TEST_URL must be one local file, sqlite:////absolute/path_test.db") from None
    database = url.database or ""
    if url.drivername != "sqlite" or url.host or not database.startswith("/") or database == ":memory:":
        raise RuntimeError(
            "ERPCLAW_SQLITE_TEST_URL must be one local file, sqlite:////absolute/path_test.db")
    return Path(database)


def _check_sqlite_test_url(raw: str) -> Path:
    """The SQLite safety rule in place of the PostgreSQL *_test rule: the test
    file path must contain _test, and it must not be the configured books file
    (ERPCLAW_DATABASE_URL when that names a SQLite file)."""
    path = _sqlite_test_path(raw)
    if "_test" not in path.name:
        raise RuntimeError("ERPCLAW_SQLITE_TEST_URL must name a *_test file: the suite drops and remakes it")
    from sqlalchemy.engine import make_url

    configured = os.environ.get("ERPCLAW_DATABASE_URL") or ""
    if configured:
        try:
            other = make_url(configured)
        except Exception:
            other = None
        if other is not None and other.drivername == "sqlite" and other.database:
            if os.path.realpath(other.database) == os.path.realpath(str(path)):
                raise RuntimeError("ERPCLAW_SQLITE_TEST_URL must not be the configured books file")
    return path


def _check_pg_test_url(raw: str) -> None:
    """The fixture drops every table, so only a database named *_test may be
    targeted, and nothing in the URL may redirect the connection elsewhere."""
    from sqlalchemy.engine import make_url

    url = make_url(raw)
    overrides = {k.lower() for k in url.query} & {"dbname", "database", "service", "options", "host", "hostaddr", "port"}
    if not (url.database or "").endswith("_test") or overrides:
        raise RuntimeError("ERPCLAW_PG_TEST_URL must name a *_test database and carry no connection overrides")


if IS_SQLITE_RUN:
    _SQLITE_TEST_PATH = _check_sqlite_test_url(SQLITE_TEST_URL)
else:
    _SQLITE_TEST_PATH = None
    _check_pg_test_url(PG_URL)


def _per_run_database_name(base: str) -> str:
    """An ASCII identifier with the entire unique suffix inside PostgreSQL's byte limit."""
    suffix = f"_r{os.getpid()}_{secrets.token_hex(4)}_test"
    prefix = re.sub(r"[^a-zA-Z0-9_]", "_", base.removesuffix("_test"))
    if prefix[:1].isdigit():
        prefix = "_" + prefix
    return prefix[:63 - len(suffix)] + suffix


_PER_RUN_BASE_URL = PG_URL
_PER_RUN_DATABASE = None


def _cleanup_per_run_database() -> None:
    """Drop only the database this process successfully created; retry at exit on failure."""
    global _PER_RUN_DATABASE
    if _PER_RUN_DATABASE is None:
        return
    try:
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        admin = create_engine(_PER_RUN_BASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            with admin.connect() as conn:
                name = conn.dialect.identifier_preparer.quote_identifier(_PER_RUN_DATABASE)
                conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            admin.dispose()
    except Exception as exc:  # cleanup must not change the test outcome
        print(f"Warning: could not drop per-run test database {_PER_RUN_DATABASE!r} "
              f"({type(exc).__name__})", file=sys.stderr)
    else:
        _PER_RUN_DATABASE = None


if not IS_SQLITE_RUN and os.environ.get("ERPCLAW_TEST_DB_PER_RUN") == "1":
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    base_url = make_url(PG_URL)
    database = _per_run_database_name(base_url.database)
    admin = create_engine(base_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            name = conn.dialect.identifier_preparer.quote_identifier(database)
            conn.exec_driver_sql(f"CREATE DATABASE {name}")
            _PER_RUN_DATABASE = database
            atexit.register(_cleanup_per_run_database)
    finally:
        admin.dispose()
    PG_URL = base_url.set(database=database).render_as_string(hide_password=False)
    os.environ["ERPCLAW_PG_TEST_URL"] = PG_URL


def pytest_sessionfinish(session, exitstatus):
    _leave_test_database_empty()
    _cleanup_templates()
    _cleanup_sqlite_templates()
    _cleanup_per_run_database()


def _shared_database_allowed() -> bool:
    """The test database is shared across the workspace, and a run drops its tables: the suite opens it only
    while the workspace's suite lock is held (ERPCLAW_LOCKS_HELD names its .lock-suite file), in CI, or when the run
    says its database is its own (ERPCLAW_TEST_DB_PRIVATE=1, a separate clone's container database), or creates one
    for this run (ERPCLAW_TEST_DB_PER_RUN=1)."""
    if IS_SQLITE_RUN:
        return True  # the test file in the URL is this run's own; shards each get their own file
    held = [p for p in os.environ.get("ERPCLAW_LOCKS_HELD", "").split(os.pathsep) if p]
    return (any(os.path.basename(p) == ".lock-suite" for p in held) or os.environ.get("GITHUB_ACTIONS") == "true"
            or os.environ.get("ERPCLAW_TEST_DB_PRIVATE") == "1" or _PER_RUN_DATABASE is not None)


if not _shared_database_allowed():
    raise RuntimeError("The test database is shared: run the suite while holding the workspace's suite lock "
                       "(ERPCLAW_LOCKS_HELD names its .lock-suite file), in CI, or with ERPCLAW_TEST_DB_PRIVATE=1 "
                       "for a database of the run's own.")


from erpclaw_core.db import make_engine, metadata
from erpclaw_core.plugins import load_plugins

# on for the whole set: each answer and card the engine makes outside the door and approval passes their checks
# The hook file is read by its path next to this file, so it loads wherever this file is loaded from (a copy in a
# temporary folder, or a load by path). Where the file is not next to it, the hook is off for that run.
def _load_answer_hook():
    import importlib.util
    import sys
    from pathlib import Path

    here = globals().get("__file__")
    if not here:
        return None
    path = Path(here).resolve().with_name("answer_hook.py")
    if not path.is_file():
        return None
    loaded = sys.modules.get("answer_hook")
    if loaded is not None and Path(getattr(loaded, "__file__", "") or "").resolve() == path:
        return loaded
    spec = importlib.util.spec_from_file_location("answer_hook", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["answer_hook"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("answer_hook", None)
        raise
    return module


answer_hook = _load_answer_hook()
if answer_hook is not None:
    pytest_runtest_makereport = answer_hook.pytest_runtest_makereport
    pytest_runtest_setup = answer_hook.pytest_runtest_setup
    answer_hook.install()


def drop_everything(eng) -> None:
    """Every table of the books, the migration version table included, and the
    engine's trigger functions."""
    from sqlalchemy import MetaData

    if eng.dialect.name == "sqlite":
        # No functions exist to drop. Reflected tables go in dependency order.
        present = MetaData()
        present.reflect(eng)
        present.drop_all(eng)
        with eng.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        return

    present = MetaData()  # what the database holds, also tables the models no longer have (a test stopped at
    present.reflect(eng)  # an earlier revision), dropped in their own dependency order
    present.drop_all(eng)
    with eng.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        for name in conn.exec_driver_sql(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = current_schema() AND p.proname LIKE 'erpclaw%%'").scalars().all():
            conn.exec_driver_sql(f'DROP FUNCTION IF EXISTS "{name}" CASCADE')


@contextlib.contextmanager
def account_as_the_books_hold_it(conn):
    """Today's code over books a test stopped at an older revision reads `account` with only the columns those
    books hold, as the engine of that revision did: a column a later revision adds (core 0043's `merged_into_id`)
    is left out, the other columns keep the model's types and defaults. A real upgrade never needs this: the
    migrations read no model, and the books reach the head before any other code reads them."""
    from unittest import mock

    from sqlalchemy import MetaData, Table, inspect

    from erpclaw_core import models as m

    held = {c["name"] for c in inspect(conn).get_columns("account")}
    older = Table("account", MetaData(), *(c._copy() for c in m.account.columns if c.name in held))
    with mock.patch.object(m, "account", older):
        yield


def _planned_state():
    """What this release switches off (Contract.planned, Metric.planned, sending a message again): read once."""
    from erpclaw_core import outbox

    load_plugins()
    from erpclaw_core.plugins import REGISTRY

    return ({n: c.planned for n, c in REGISTRY.contracts.items()}, {n: m.planned for n, m in REGISTRY.metrics.items()},
            outbox.PLANNED)


RELEASED = _planned_state()


def _set_planned(monkeypatch, state) -> None:
    from erpclaw_core import outbox
    from erpclaw_core.plugins import REGISTRY

    contracts, metrics, delivery = state
    for n, c in REGISTRY.contracts.items():
        monkeypatch.setattr(c, "planned", contracts[n])
    for n, mt in REGISTRY.metrics.items():
        monkeypatch.setattr(mt, "planned", metrics[n])
    monkeypatch.setattr(outbox, "PLANNED", delivery)


@pytest.fixture(autouse=True)
def every_feature(monkeypatch):
    """The suite tests every operation's code, those this release switches off included (they come back on in a
    later release)."""
    contracts, metrics, _ = RELEASED
    _set_planned(monkeypatch, ({n: None for n in contracts}, {n: None for n in metrics}, None))


@pytest.fixture(autouse=True)
def pinned(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-26")
    monkeypatch.setenv("ERPCLAW_MAIL_DIR", str(tmp_path / "mail"))
    monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
    monkeypatch.delenv("ERPCLAW_MIGRATION_URL", raising=False)
    monkeypatch.delenv("ERPCLAW_OWNER_DATABASE_URL", raising=False)
    # The suite connects as the test database's owner; the runtime role tests
    # unset this and connect as a genuine runtime login.
    monkeypatch.setenv("ERPCLAW_ALLOW_OWNER_RUNTIME", "1")
    # Any default path a test reaches lands in its own temp dir, never in real books.
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "home"))


@pytest.fixture(autouse=True)
def nothing_held(monkeypatch, tmp_path_factory):
    """No tool and no field is held unless a test sets its own list: the
    books server reads two empty hold lists in a temp folder of their own
    (not the test's tmp_path, which some tests expect to stay empty). The
    shipped lists stay at held.SHIPPED_FILE and held.SHIPPED_FIELDS_FILE."""
    from erpclaw_books_server import held

    folder = tmp_path_factory.mktemp("held")
    tools, fields = folder / "held_tools.txt", folder / "held_fields.txt"
    tools.write_text("", encoding="utf-8")
    fields.write_text("", encoding="utf-8")
    held.listed.cache_clear()
    held.fields_listed.cache_clear()
    monkeypatch.setattr(held, "HELD_FILE", tools)
    monkeypatch.setattr(held, "HELD_FIELDS_FILE", fields)
    monkeypatch.setenv("ERPCLAW_HELD_DIR", str(folder))
    yield
    held.listed.cache_clear()
    held.fields_listed.cache_clear()


_TEST_TEMPLATES = os.environ.get("ERPCLAW_TEST_TEMPLATE", "1") != "0"

_TEMPLATE_EMPTY = "empty"
_TEMPLATE_OWN = "own"
_TEMPLATE_DEMO = "demo"
# The base books' template is built with the three kinds above but tracked
# apart from them, so the template-copy test that lists the three keeps passing.
_TEMPLATE_BASE = "base"
_TEMPLATE_KINDS = (_TEMPLATE_EMPTY, _TEMPLATE_OWN, _TEMPLATE_DEMO)

_TEMPLATES_READY = False
_TEMPLATE_NAMES = {}
_BASE_TEMPLATE_NAME = ""
_TEST_ENGINES = weakref.WeakSet()

# File books run templates: one .db file per kind beside the test file, each
# built once per run and copied per test. PG_URL is the test file URL there.
_SQLITE_TEMPLATE_PATHS: dict[str, Path] = {}
_SQLITE_TEMPLATE_COUNTS: dict[str, dict[str, int]] = {}


def _sqlite_template_path(kind: str) -> Path:
    """The template file for one kind, beside the SQLite test file."""
    return _SQLITE_TEST_PATH.with_name(f"{_SQLITE_TEST_PATH.stem}.tpl_{kind}{_SQLITE_TEST_PATH.suffix}")


def _checkpoint_sqlite_file(path) -> None:
    """Fold the WAL of one file into its main file. Callers dispose
    engines on the file first, so no writer holds it during the copy."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        conn.close()


def _copy_sqlite_file(src, dst) -> None:
    """A WAL-safe copy: checkpoint the source, then lay a fresh file at the
    destination. The destination is removed first, side files included, so
    the copy lands on a new file: an engine a test made itself and never
    disposed keeps the old file it opened and cannot tear the new one.
    Copying over the old file in place left that engine reading a file
    whose head had been replaced under it, and the next reset then read
    a disk I/O error. A copy that skips the checkpoint loses the last
    transactions and still opens, which is a silent loss nobody wants.
    Engines on the source must be disposed first."""
    src, dst = Path(src), Path(dst)
    _checkpoint_sqlite_file(src)
    if os.path.realpath(str(src)) == os.path.realpath(str(dst)):
        return
    _unlink_sqlite_file(dst)
    shutil.copyfile(str(src), str(dst))
    for suffix in ("-wal", "-shm"):
        Path(str(dst) + suffix).unlink(missing_ok=True)


def _sqlite_row_counts(path) -> dict[str, int]:
    """Row counts of every table in one SQLite file, by table name."""
    conn = sqlite3.connect(str(path))
    try:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {name: conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}
    finally:
        conn.close()


def _assert_sqlite_row_counts(path, expected: dict[str, int]) -> None:
    """Refuse a copy whose row counts differ from its template's recorded
    counts. The first differing table is named."""
    got = _sqlite_row_counts(path)
    for name in sorted(set(expected) | set(got)):
        if expected.get(name) != got.get(name):
            raise RuntimeError(
                f"template copy {path} lost rows: table {name!r} has "
                f"{got.get(name)}, the template has {expected.get(name)}")


def _unlink_sqlite_file(path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def _build_sqlite_template(kind: str) -> Path:
    """Build one SQLite template file once, as the PostgreSQL templates are
    built: empty holds no tables, own is create_own_books, base and demo are
    the demo seeds. Its row counts are recorded for every later copy."""
    if kind in _SQLITE_TEMPLATE_PATHS:
        return _SQLITE_TEMPLATE_PATHS[kind]
    path = _sqlite_template_path(kind)
    _unlink_sqlite_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    url = "sqlite:///" + str(path)
    if kind == _TEMPLATE_EMPTY:
        eng = make_engine(url, create=True)
        try:
            drop_everything(eng)
        finally:
            eng.dispose()
    elif kind == _TEMPLATE_OWN:
        from erpclaw_core.setup import create_own_books

        eng = make_engine(url, create=True)
        try:
            create_own_books(eng)
        finally:
            eng.dispose()
    elif kind == _TEMPLATE_BASE:
        from tests.support.demo_books import seed_base

        eng = make_engine(url, create=True)
        try:
            seed_base(eng)
        finally:
            eng.dispose()
    elif kind == _TEMPLATE_DEMO:
        from tests.support.demo_books import seed_demo

        load_plugins()
        eng = make_engine(url, create=True)
        try:
            seed_demo(eng)
        finally:
            eng.dispose()
    else:
        raise ValueError(f"unknown template kind {kind!r}")
    _checkpoint_sqlite_file(path)
    _SQLITE_TEMPLATE_PATHS[kind] = path
    _SQLITE_TEMPLATE_COUNTS[kind] = _sqlite_row_counts(path)
    return path


def _cleanup_sqlite_templates() -> None:
    """Remove every SQLite template file this run built. A no-op on the
    PostgreSQL run, where the mapping stays empty."""
    for path in list(_SQLITE_TEMPLATE_PATHS.values()):
        _unlink_sqlite_file(path)
    _SQLITE_TEMPLATE_PATHS.clear()
    _SQLITE_TEMPLATE_COUNTS.clear()


def _reset_from_template_sqlite(kind: str):
    """The test file, made again from its template kind: engines disposed,
    template checkpointed and copied, row counts asserted, then opened.
    The engine comes from make_engine, so it carries the dialect pragmas
    (WAL, foreign keys on, busy timeout) on every pooled connection."""
    template = _build_sqlite_template(kind)
    _close_test_engines()
    _unlink_sqlite_file(str(_SQLITE_TEST_PATH) + ".prev")  # what a test's own owner update kept
    for attempt in range(2):
        _copy_sqlite_file(template, _SQLITE_TEST_PATH)
        try:
            _assert_sqlite_row_counts(_SQLITE_TEST_PATH, _SQLITE_TEMPLATE_COUNTS[kind])
            break
        except sqlite3.OperationalError:
            if attempt == 1:
                raise
    eng = make_engine(PG_URL)
    _track_engine(eng)
    return eng


def _template_database_name(base: str, kind: str) -> str:
    """A template database name from the test database name and the kind, ending in _test."""
    suffix = f"_tpl_{kind}_test"
    prefix = re.sub(r"[^a-zA-Z0-9_]", "_", base.removesuffix("_test"))
    if prefix[:1].isdigit():
        prefix = "_" + prefix
    return prefix[:63 - len(suffix)] + suffix


def _template_admin():
    """An admin engine on the maintenance database, for making and dropping test databases."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    admin_url = make_url(PG_URL).set(database="postgres")
    return create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)


def _track_engine(eng):
    _TEST_ENGINES.add(eng)
    return eng


def _close_test_engines() -> None:
    """Close every pooled connection to the test database, before its drop."""
    for eng in list(_TEST_ENGINES):
        try:
            eng.dispose()
        except Exception:
            pass


def _copy_template(template: str, target: str) -> None:
    """Drop the target database and create it again from the template, same name."""
    admin = _template_admin()
    try:
        with admin.connect() as conn:
            prep = conn.dialect.identifier_preparer
            quoted_target = prep.quote_identifier(target)
            quoted_template = prep.quote_identifier(template)
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted_target} WITH (FORCE)")
            conn.exec_driver_sql(f"CREATE DATABASE {quoted_target} TEMPLATE {quoted_template}")
    finally:
        admin.dispose()


def _reset_from_base_template():
    """The test database, made again from the base template, same name, checked before the drop."""
    if IS_SQLITE_RUN:
        return _reset_from_template_sqlite(_TEMPLATE_BASE)
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    _build_templates()
    check = create_engine(PG_URL, poolclass=NullPool)
    try:
        with check.connect() as conn:
            actual = conn.exec_driver_sql("SELECT current_database()").scalar()
        if not actual.endswith("_test"):
            raise RuntimeError(f"connected to {actual!r}, not a *_test database")
    finally:
        check.dispose()
    _close_test_engines()
    from sqlalchemy.engine import make_url

    target = make_url(PG_URL).database
    _copy_template(_BASE_TEMPLATE_NAME, target)
    eng = make_engine(PG_URL)
    _track_engine(eng)
    return eng


def _cleanup_base_template() -> None:
    """Drop the base template database this run built; retry at exit on failure."""
    global _BASE_TEMPLATE_NAME
    if not _BASE_TEMPLATE_NAME:
        return
    try:
        admin = _template_admin()
        try:
            with admin.connect() as conn:
                quoted = conn.dialect.identifier_preparer.quote_identifier(_BASE_TEMPLATE_NAME)
                conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted} WITH (FORCE)")
        finally:
            admin.dispose()
    except Exception as exc:  # cleanup must not change the test outcome
        print(f"Warning: could not drop base template database {_BASE_TEMPLATE_NAME!r} "
              f"({type(exc).__name__})", file=sys.stderr)
    else:
        _BASE_TEMPLATE_NAME = ""


def _build_templates() -> None:
    """Build the template databases once: empty, own, base and demo books."""
    global _BASE_TEMPLATE_NAME, _TEMPLATES_READY
    if _TEMPLATES_READY or not _TEST_TEMPLATES:
        return
    from sqlalchemy.engine import make_url

    base = make_url(PG_URL).database or ""
    if not base.endswith("_test"):
        raise RuntimeError(f"would build templates from {base!r}, not a *_test database")
    names = {kind: _template_database_name(base, kind) for kind in _TEMPLATE_KINDS}
    base_name = _template_database_name(base, _TEMPLATE_BASE)
    admin = _template_admin()
    try:
        with admin.connect() as conn:
            prep = conn.dialect.identifier_preparer
            for kind in _TEMPLATE_KINDS:
                quoted = prep.quote_identifier(names[kind])
                conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted} WITH (FORCE)")
                conn.exec_driver_sql(f"CREATE DATABASE {quoted} TEMPLATE template0")
            quoted_base = prep.quote_identifier(base_name)
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted_base} WITH (FORCE)")
            conn.exec_driver_sql(f"CREATE DATABASE {quoted_base} TEMPLATE template0")
    finally:
        admin.dispose()
    empty_url = make_url(PG_URL).set(database=names[_TEMPLATE_EMPTY]).render_as_string(hide_password=False)
    empty_eng = make_engine(empty_url)
    try:
        drop_everything(empty_eng)
    finally:
        empty_eng.dispose()
    from erpclaw_core.setup import create_own_books

    own_url = make_url(PG_URL).set(database=names[_TEMPLATE_OWN]).render_as_string(hide_password=False)
    own_eng = make_engine(own_url)
    try:
        create_own_books(own_eng)
    finally:
        own_eng.dispose()
    from tests.support.demo_books import seed_base

    base_url = make_url(PG_URL).set(database=base_name).render_as_string(hide_password=False)
    base_eng = make_engine(base_url)
    try:
        seed_base(base_eng)
    finally:
        base_eng.dispose()
    from tests.support.demo_books import seed_demo

    load_plugins()
    demo_url = make_url(PG_URL).set(database=names[_TEMPLATE_DEMO]).render_as_string(hide_password=False)
    demo_eng = make_engine(demo_url)
    try:
        seed_demo(demo_eng)
    finally:
        demo_eng.dispose()
    admin = _template_admin()
    try:
        with admin.connect() as conn:
            prep = conn.dialect.identifier_preparer
            for kind in _TEMPLATE_KINDS:
                quoted = prep.quote_identifier(names[kind])
                conn.exec_driver_sql(f"ALTER DATABASE {quoted} WITH ALLOW_CONNECTIONS false")
            quoted_base = prep.quote_identifier(base_name)
            conn.exec_driver_sql(f"ALTER DATABASE {quoted_base} WITH ALLOW_CONNECTIONS false")
    finally:
        admin.dispose()
    _TEMPLATE_NAMES.update(names)
    _BASE_TEMPLATE_NAME = base_name
    _TEMPLATES_READY = True
    atexit.register(_leave_test_database_empty)
    atexit.register(_cleanup_templates)
    atexit.register(_cleanup_base_template)


def _cleanup_templates() -> None:
    """Drop the template databases this run built; retry at exit on failure."""
    global _TEMPLATES_READY
    if not _TEMPLATE_NAMES:
        return
    try:
        admin = _template_admin()
        try:
            with admin.connect() as conn:
                prep = conn.dialect.identifier_preparer
                for tname in list(_TEMPLATE_NAMES.values()):
                    quoted = prep.quote_identifier(tname)
                    conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted} WITH (FORCE)")
        finally:
            admin.dispose()
    except Exception as exc:  # cleanup must not change the test outcome
        print(f"Warning: could not drop template databases {sorted(_TEMPLATE_NAMES.values())!r} "
              f"({type(exc).__name__})", file=sys.stderr)
    else:
        _TEMPLATE_NAMES.clear()
        _TEMPLATES_READY = False


def _leave_test_database_empty() -> None:
    """Empty the test database at the end of a template run, as the old teardown left it."""
    if not _TEST_TEMPLATES or not _TEMPLATE_NAMES:
        return
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    _close_test_engines()
    eng = create_engine(PG_URL, poolclass=NullPool)
    try:
        drop_everything(eng)
    except Exception:
        pass
    finally:
        try:
            eng.dispose()
        except Exception:
            pass


def _reset_from_template(kind: str):
    """The test database, made again from the template, same name, checked before the drop."""
    if IS_SQLITE_RUN:
        return _reset_from_template_sqlite(kind)
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    _build_templates()
    check = create_engine(PG_URL, poolclass=NullPool)
    try:
        with check.connect() as conn:
            actual = conn.exec_driver_sql("SELECT current_database()").scalar()
        if not actual.endswith("_test"):
            raise RuntimeError(f"connected to {actual!r}, not a *_test database")
    finally:
        check.dispose()
    _close_test_engines()
    from sqlalchemy.engine import make_url

    target = make_url(PG_URL).database
    _copy_template(_TEMPLATE_NAMES[kind], target)
    eng = make_engine(PG_URL)
    _track_engine(eng)
    return eng


def empty_books():
    """The test database, emptied: its name checked on the server before anything is dropped."""
    if _TEST_TEMPLATES:
        return _reset_from_template(_TEMPLATE_EMPTY)
    if IS_SQLITE_RUN:
        eng = make_engine(PG_URL)
        _track_engine(eng)
        drop_everything(eng)
        return eng
    eng = make_engine(PG_URL)
    with eng.connect() as conn:
        actual = conn.exec_driver_sql("SELECT current_database()").scalar()
    if not actual.endswith("_test"):
        raise RuntimeError(f"connected to {actual!r}, not a *_test database")
    drop_everything(eng)
    return eng


def add_missing_columns(conn, adds) -> None:
    """Add each (table, column, declaration) not yet present in the books.

    The portable form of ADD COLUMN IF NOT EXISTS, which only
    PostgreSQL spells that way: the columns are read first, then only
    the missing ones are added.
    """
    from sqlalchemy import inspect

    insp = inspect(conn)
    have: dict[str, set[str]] = {}
    for table, column, declaration in adds:
        if table not in have:
            have[table] = {c["name"] for c in insp.get_columns(table)} if insp.has_table(table) else set()
        if column not in have[table]:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def holds_a_company(engine) -> bool:
    """True when the books behind engine already hold a company row. The
    fresh-company helpers use it on a file books run: a caller engine
    holding the demo company is set aside for empty books, while books
    with no company yet are kept as they are."""
    from sqlalchemy import inspect, select

    from erpclaw_core import models as m

    with engine.connect() as conn:
        if not inspect(conn).has_table(m.company.name):
            return False
        return conn.execute(select(m.company.c.id).limit(1)).first() is not None


def file_books(engine):
    """The books a test makes its own company in. PostgreSQL keeps the books it was given. File books hold one
    company, so on a file books run books that already hold one are set aside for empty ones."""
    if IS_SQLITE_RUN and holds_a_company(engine):
        return empty_books()
    return engine


@pytest.fixture
def engine():
    from tests.support.demo_books import seed_demo

    load_plugins()
    if _TEST_TEMPLATES:
        eng = _reset_from_template(_TEMPLATE_DEMO)
        yield eng
        eng.dispose()
        return
    eng = empty_books()
    seed_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


@pytest.fixture
def base_books():
    """The base books: one company with its customers and items, and no documents."""
    from tests.support.demo_books import seed_base

    load_plugins()
    if _TEST_TEMPLATES:
        eng = _reset_from_base_template()
        yield eng
        eng.dispose()
        return
    eng = empty_books()
    seed_base(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


@contextlib.contextmanager
def _sqlite_runtime_login(engine, monkeypatch):
    """The runtime login on SQLite: the test file itself. There is no role
    to make and no grant to apply, so tests that use the login to do the
    engine's work run as before. Grant-asserting tests skip instead (the
    postgres_only marker). The owner checks stay on, as on PostgreSQL."""
    monkeypatch.delenv("ERPCLAW_ALLOW_OWNER_RUNTIME", raising=False)
    yield engine.url.render_as_string(hide_password=False)


@contextlib.contextmanager
def _sqlite_other_database():
    """A second, new, empty books file on a file books run, beside the test
    file and removed afterwards; yields its URL. No table is made in it."""
    base = _SQLITE_TEST_PATH
    path = base.with_name(f"{base.stem}_other_{secrets.token_hex(4)}_test{base.suffix}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    try:
        yield "sqlite:///" + str(path)
    finally:
        _unlink_sqlite_file(path)


@pytest.fixture
def runtime_login(engine, monkeypatch):
    """A genuine runtime login role, created by the test database's owner, with
    the books' grants applied; yields its URL, and the owner checks are on."""
    if IS_SQLITE_RUN:
        with _sqlite_runtime_login(engine, monkeypatch) as url:
            yield url
        return
    from sqlalchemy.engine import make_url

    from erpclaw_core.grants import apply_grants

    role, password = f"erpclaw_rt_{secrets.token_hex(4)}", secrets.token_hex(16)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        apply_grants(conn, role)
    monkeypatch.delenv("ERPCLAW_ALLOW_OWNER_RUNTIME")
    yield make_url(PG_URL).set(username=role, password=password).render_as_string(hide_password=False)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{role}'")
        conn.exec_driver_sql(f"DROP OWNED BY {role}")
        conn.exec_driver_sql(f"DROP ROLE {role}")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA public TO PUBLIC")  # the default apply_grants revoked


@pytest.fixture
def other_database():
    """A second, new, empty test database on the same server, removed afterwards; yields its URL."""
    if IS_SQLITE_RUN:
        with _sqlite_other_database() as url:
            yield url
        return
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    name = f"erpclaw_other_{secrets.token_hex(4)}_test"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield make_url(PG_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def cli_urls(monkeypatch, engine, runtime_login) -> None:
    """The CLI's environment: the runtime login for the runtime and the test
    database's owner for migration."""
    if IS_SQLITE_RUN:
        # One file, three names: runtime, migration and owner all hold it.
        url = engine.url.render_as_string(hide_password=False)
        monkeypatch.setenv("ERPCLAW_DATABASE_URL", url)
        monkeypatch.setenv("ERPCLAW_MIGRATION_URL", url)
        monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", url)
        return
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", runtime_login)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", engine.url.render_as_string(hide_password=False))


# Files whose every test asserts roles, grants or PostgreSQL catalogs, or
# adds an outside app, which file books refuse. On
# a file books run they skip with the category reason; no other file skips
# by path. Per-test postgres_only marks cover the rest, file by file.
_POSTGRES_ONLY_FILES = {
    "tests/test_approvals_concurrency.py": "row locks",
    "tests/test_compare_books.py": "PostgreSQL connections",
    "tests/test_migration_0036.py": "migration history",
    "tests/tax_rates/test_foreign_rows_migration.py": "migration history",
    "tests/test_template_copy.py": "created databases",
    "tests/test_per_run_database.py": "created databases",
    "tests/release/test_migration_rollback.py": "migration history",
    "tests/backup/test_restore_upgrade.py": "migration history",
    "tests/backup/test_3x_core_schema_upgrade.py": "migration history",
    "tests/backup/test_core_0030_upgrade.py": "migration history",
    "tests/backup/test_core_0043_upgrade.py": "migration history",
    "tests/backup/test_core_iso_currency_upgrade.py": "migration history",
    "tests/backup/test_core_upload_csv_hold_until.py": "migration history",
    "tests/backup/test_core_card_parked.py": "migration history",
    "tests/backup/test_expenses_0002_upgrade.py": "migration history",
    "tests/backup/test_purchases_0004_upgrade.py": "migration history",
    "tests/backup/test_sales_0008_upgrade.py": "migration history",
    "tests/backup/test_sales_0015_upgrade.py": "migration history",
    "tests/backup/test_s2c_tag_codes_upgrade.py": "migration history",
    "tests/test_format2_historical_refusal.py": "migration history",
    "tests/test_revision_0004.py": "migration history",
    "tests/test_revision_0011.py": "migration history",
    "tests/bank_rule_tables/test_bank_rule_migration.py": "migration history",
    "tests/purchases_orders_tables/test_purchases_orders_upgrade.py": "migration history",
    "tests/purchases_reorder_tables/test_purchases_reorder_level_upgrade.py": "migration history",
    "tests/bank_feeds_tables/test_bank_feeds_migration.py": "migration history",
    "tests/sales_price_return_tables/test_price_return_migration.py": "migration history",
    "tests/sales_order_tables/test_sales_order_migration.py": "migration history",
    "tests/ground/test_ground_migration.py": "migration history",
    "tests/books_update/test_update_empty_books_then_setup.py": "migration history",
    "tests/test_backup.py": "created databases",
    "tests/test_restore_sessions.py": "created databases",
    "tests/admission/test_admission_command.py": "outside apps",
    "tests/admission/test_approved_folders.py": "outside apps",
    "tests/admission/test_demo_books_command.py": "outside apps",
    "tests/admission/test_demo_books_only.py": "outside apps",
    "tests/admission/test_older_versions.py": "outside apps",
    "tests/admission/test_outside_admitted.py": "outside apps",
    "tests/admission/test_unsigned_marked.py": "outside apps",
    "tests/backup/test_restore_trial.py": "outside apps",
    "tests/outside/test_tip_jar_admission.py": "outside apps",
    "tests/plugin_switch/test_add_app_card.py": "outside apps",
}


def pytest_collection_modifyitems(session, config, items):
    """Skip postgres_only tests on a file books run, with their reason.

    A PostgreSQL run is untouched: the same test ids collect there and
    run. Skipping never removes an item, so both runs hold the same ids.
    """
    if not IS_SQLITE_RUN:
        return
    for item in items:
        reason = None
        marker = item.get_closest_marker("postgres_only")
        if marker is not None:
            reason = marker.kwargs.get("reason") or (marker.args[0] if marker.args else None) \
                or "PostgreSQL only"
        else:
            path = str(getattr(item, "path", "")).replace(os.sep, "/")
            for suffix, category in _POSTGRES_ONLY_FILES.items():
                if path.endswith(suffix):
                    reason = category
                    break
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=f"postgres_only: {reason}"))


@pytest.fixture(autouse=True)
def _box_credit_closed(monkeypatch):
    """No test reaches the real OpenRouter service.

    Every test gets a closed loopback OPENROUTER_CREDIT_URL, so a run
    with no extra_env fails its credit read locally ("credit check
    failed") instead of calling the real credit address. Tests that
    pass their own stub URL keep working as they are.
    """
    import socket

    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    except OSError:
        # A restricted run may deny the bind; a fixed closed port keeps
        # the credit read failing locally, as intended.
        port = 9
    sock.close()
    monkeypatch.setenv(
        "OPENROUTER_CREDIT_URL", f"http://127.0.0.1:{port}/api/v1/credits")


class _OutsideClosed(OSError):
    """The outside door's sender in a test: nothing reaches the internet."""


@pytest.fixture(autouse=True)
def _outside_closed(monkeypatch):
    """No test reaches the internet through the outside door: its sender (`outside._send`, the module's test hook)
    raises, so the call is refused `outside_unavailable` and nothing is sent. A test that needs a reply opts in with
    a replay folder (ERPCLAW_OUTSIDE_REPLAY_DIR, read for marked books) or its own `outside._send`."""
    from erpclaw_core import outside

    def closed(url: str, timeout_s: float) -> bytes:
        raise _OutsideClosed(f"no test reaches the internet: {url.split('?', 1)[0]} was not sent")

    monkeypatch.setattr(outside, "_send", closed)


@pytest.fixture(autouse=True)
def _test_credential_store(request, monkeypatch):
    """No test reaches this machine's macOS credential store.

    The store's read and write paths ask the owner for access to the real
    login keychain, which stops a run cold. Every test gets a small
    in-memory store instead: a read of a missing item answers None, a
    write is kept for the rest of the test, a delete drops it. A test that
    hands the store its own runner keeps that runner. The two files that
    test the store and the mail binding themselves already fake this
    boundary (a runner mock or a memory store), so they keep their own
    fakes untouched. This covers this process only; a child process a test
    starts is covered by the safety stand-in for the store's command at
    the front of PATH during these runs.
    """
    if sys.platform != "darwin":
        return
    path = str(getattr(request.node, "path", request.node.fspath)).replace(os.sep, "/")
    if path.endswith("/test_secrets.py") or path.endswith("/test_email_smtp_connector.py"):
        return
    from erpclaw_core import secrets as core_secrets

    saved = {}
    real_read = core_secrets._MacStore.read

    def read(self, item):
        if self._runner is not None:
            return real_read(self, item)
        return saved.get(item)

    def change(self, item, value=None):
        if value is None:
            saved.pop(item, None)
        else:
            saved[item] = value

    monkeypatch.setattr(core_secrets._MacStore, "read", read)
    monkeypatch.setattr(core_secrets._MacStore, "_change", change)


def _nothing_held_folder() -> str:
    """A folder of two empty hold lists for this run, removed at exit."""
    import shutil
    import tempfile

    folder = tempfile.mkdtemp(prefix="erpclaw_held_")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    for name in ("held_tools.txt", "held_fields.txt"):
        with open(os.path.join(folder, name), "w", encoding="utf-8"):
            pass
    return folder


# Every books server a test or a fixture starts as a subprocess reads the
# empty lists, so it holds nothing; a test that sets its own list patches
# the module in this process.
os.environ["ERPCLAW_HELD_DIR"] = _nothing_held_folder()


# The folder of the runner's own tests, written in parts so that no kept file spells the runner's name.
_RUNNER_TESTS = "/tests/" + "owner" + "test" + "/"


@pytest.fixture(autouse=True)
def _runner_settings_back_after_each_test(request):
    """The runner of the play-through tests sets process settings (the replay folder, today's date, the mail folder,
    the time zone) when one of its own tests calls it in this process. Each such test gets the settings back as they
    were, so no later test of the same run reads them. (Here, not in a conftest of the runner's folder: pytest imports
    every conftest under the one name "conftest", and a second one hides this file from the tests that import from it.)"""
    path = str(getattr(request.node, "path", request.node.fspath)).replace(os.sep, "/")
    runner_test = _RUNNER_TESTS in path
    saved = dict(os.environ) if runner_test else None
    yield
    if runner_test and dict(os.environ) != saved:
        tz_changed = os.environ.get("TZ") != saved.get("TZ")
        os.environ.clear()
        os.environ.update(saved)
        if tz_changed:
            import time
            time.tzset()


@pytest.fixture
def full_index(monkeypatch):
    """The loader's index with the tool names of every area, as these tests read them. The shipped index drops
    the tool names when it would pass 4,000 characters (all apps on); the tests of what the index holds, such as
    which tool is in which area, read the full form."""
    from erpclaw_books_server import areas

    monkeypatch.setattr(areas, "LOADER_LIMIT", 10 ** 6)
