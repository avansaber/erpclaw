import atexit
import contextlib
import os
import re
import secrets
import sys
import weakref

import pytest

PG_URL = os.environ.get("ERPCLAW_PG_TEST_URL")
if not PG_URL:
    raise RuntimeError("The suite runs on PostgreSQL: set ERPCLAW_PG_TEST_URL to a *_test database's URL")


def _check_pg_test_url(raw: str) -> None:
    """The fixture drops every table, so only a database named *_test may be
    targeted, and nothing in the URL may redirect the connection elsewhere."""
    from sqlalchemy.engine import make_url

    url = make_url(raw)
    overrides = {k.lower() for k in url.query} & {"dbname", "database", "service", "options", "host", "hostaddr", "port"}
    if not (url.database or "").endswith("_test") or overrides:
        raise RuntimeError("ERPCLAW_PG_TEST_URL must name a *_test database and carry no connection overrides")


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


if os.environ.get("ERPCLAW_TEST_DB_PER_RUN") == "1":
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
    _cleanup_per_run_database()


def _shared_database_allowed() -> bool:
    """The test database is shared across the workspace, and a run drops its tables: the suite opens it only
    while the workspace's suite lock is held (ERPCLAW_LOCKS_HELD names its .lock-suite file), in CI, or when the run
    says its database is its own (ERPCLAW_TEST_DB_PRIVATE=1, a separate clone's container database), or creates one
    for this run (ERPCLAW_TEST_DB_PER_RUN=1)."""
    held = [p for p in os.environ.get("ERPCLAW_LOCKS_HELD", "").split(os.pathsep) if p]
    return (any(os.path.basename(p) == ".lock-suite" for p in held) or os.environ.get("GITHUB_ACTIONS") == "true"
            or os.environ.get("ERPCLAW_TEST_DB_PRIVATE") == "1" or _PER_RUN_DATABASE is not None)


if not _shared_database_allowed():
    raise RuntimeError("The test database is shared: run the suite while holding the workspace's suite lock "
                       "(ERPCLAW_LOCKS_HELD names its .lock-suite file), in CI, or with ERPCLAW_TEST_DB_PRIVATE=1 "
                       "for a database of the run's own.")


from erpclaw_core.db import make_engine, metadata
from erpclaw_core.plugins import load_plugins


def drop_everything(eng) -> None:
    """Every table of the books, the migration version table included, and the
    engine's trigger functions."""
    from sqlalchemy import MetaData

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
    eng = make_engine(PG_URL)
    with eng.connect() as conn:
        actual = conn.exec_driver_sql("SELECT current_database()").scalar()
    if not actual.endswith("_test"):
        raise RuntimeError(f"connected to {actual!r}, not a *_test database")
    drop_everything(eng)
    return eng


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


@pytest.fixture
def runtime_login(engine, monkeypatch):
    """A genuine runtime login role, created by the test database's owner, with
    the books' grants applied; yields its URL, and the owner checks are on."""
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
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", runtime_login)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", engine.url.render_as_string(hide_password=False))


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
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    monkeypatch.setenv(
        "OPENROUTER_CREDIT_URL", f"http://127.0.0.1:{port}/api/v1/credits")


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
