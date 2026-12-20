"""The file books run of the tests itself.

Its setup lives in tests/conftest.py and tests/support/books.py. This file
loads that conftest by path, once per kind of run, so each setup is proved
on its own. Money never appears here; no PostgreSQL server is touched.
"""
from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[2]
CONFTEST = ROOT / "tests" / "conftest.py"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_loads = 0


def load_conftest(monkeypatch, tmp_path, file_books_run=True):
    """A fresh copy of tests/conftest.py under one run's environment."""
    global _loads
    _loads += 1
    if file_books_run:
        monkeypatch.setenv("ERPCLAW_SQLITE_TEST_URL",
                           "sqlite:///" + str(tmp_path / "run_test.db"))
        monkeypatch.delenv("ERPCLAW_PG_TEST_URL", raising=False)
        monkeypatch.delenv("ERPCLAW_TEST_DB_PER_RUN", raising=False)
        monkeypatch.delenv("ERPCLAW_DATABASE_URL", raising=False)
        monkeypatch.delenv("ERPCLAW_TEST_DB_PRIVATE", raising=False)
    else:
        monkeypatch.delenv("ERPCLAW_SQLITE_TEST_URL", raising=False)
        monkeypatch.setenv("ERPCLAW_PG_TEST_URL", "postgresql://u:x@127.0.0.1/erpclaw_test")
        monkeypatch.setenv("ERPCLAW_TEST_DB_PRIVATE", "1")
    name = f"erpclaw_run_conftest_{_loads}"
    spec = importlib.util.spec_from_file_location(name, CONFTEST)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _counts(path):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT COUNT(*) FROM party").fetchone()[0], \
            conn.execute("SELECT COUNT(*) FROM company").fetchone()[0]
    finally:
        conn.close()


def test_sqlite_run_url_safety(tmp_path, monkeypatch):
    """A file books run needs no PostgreSQL URL. Its file must be a local
    *_test file, and never the configured books file."""
    mod = load_conftest(monkeypatch, tmp_path, file_books_run=True)
    assert mod.IS_SQLITE_RUN and mod.PG_URL == mod.SQLITE_TEST_URL
    assert mod._SQLITE_TEST_PATH == tmp_path / "run_test.db"
    assert mod._shared_database_allowed()  # the run's own file, no lock needed
    good = "sqlite:///" + str(tmp_path / "run_test.db")
    assert mod._check_sqlite_test_url(good) == tmp_path / "run_test.db"
    for bad in ("sqlite:///run_test.db", "sqlite:///:memory:",
                "postgresql://u:x@127.0.0.1/erpclaw_test",
                "sqlite:///" + str(tmp_path / "books.db")):  # no _test in the name
        with pytest.raises(RuntimeError):
            mod._check_sqlite_test_url(bad)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", good)
    with pytest.raises(RuntimeError, match="configured books file"):
        mod._check_sqlite_test_url(good)


def test_template_copy_row_counts_and_wal(tmp_path, monkeypatch):
    """A template copy made while the last rows sit in the WAL keeps
    every row, and a copy that lost rows refuses by name."""
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id

    mod = load_conftest(monkeypatch, tmp_path, file_books_run=True)
    eng = mod._reset_from_template_sqlite(mod._TEMPLATE_OWN)
    try:
        recorded = mod._SQLITE_TEMPLATE_COUNTS[mod._TEMPLATE_OWN]
        assert recorded["company"] == 1 and recorded["party"] == 0
        with eng.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            for cust in ("Cust One", "Cust Two"):
                conn.execute(m.party.insert().values(
                    id=new_id(), company_id=cid, kind="customer", name=cust))
        # The engine stays open: the new rows are committed in the WAL.
        copy_path = tmp_path / "copy_test.db"
        mod._copy_sqlite_file(mod._SQLITE_TEST_PATH, copy_path)
        assert _counts(copy_path) == (2, 1)
        mod._assert_sqlite_row_counts(copy_path, mod._sqlite_row_counts(mod._SQLITE_TEST_PATH))
        raw = sqlite3.connect(str(copy_path))
        raw.execute("DELETE FROM party WHERE name = 'Cust Two'")
        raw.commit()
        raw.close()
        with pytest.raises(RuntimeError, match="party"):
            mod._assert_sqlite_row_counts(copy_path, mod._sqlite_row_counts(mod._SQLITE_TEST_PATH))
    finally:
        eng.dispose()
        mod._cleanup_sqlite_templates()
    assert not list(tmp_path.glob("*.tpl_*.db*"))


def test_test_engine_pragmas_and_foreign_keys(tmp_path, monkeypatch):
    """Every test engine carries the dialect pragmas, so a
    dangling foreign key fails instead of passing in silence."""
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id

    mod = load_conftest(monkeypatch, tmp_path, file_books_run=True)
    eng = mod._reset_from_template_sqlite(mod._TEMPLATE_OWN)
    try:
        with eng.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one().lower() == "wal"
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
            before = conn.execute(text("SELECT COUNT(*) FROM party")).scalar_one()
        with pytest.raises(IntegrityError):
            with eng.begin() as conn:
                conn.execute(m.party.insert().values(
                    id=new_id(), company_id="no-such-company", kind="customer", name="Cust"))
        with eng.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM party")).scalar_one() == before
    finally:
        eng.dispose()
        mod._cleanup_sqlite_templates()


def test_runtime_login_other_database_and_cli_urls(tmp_path, monkeypatch):
    """The runtime login yields the file URL, other_database yields
    a second temp file, and cli_urls names one file in all three variables."""
    from erpclaw_core.db import make_engine

    mod = load_conftest(monkeypatch, tmp_path, file_books_run=True)
    eng = mod._reset_from_template_sqlite(mod._TEMPLATE_OWN)
    try:
        monkeypatch.setenv("ERPCLAW_ALLOW_OWNER_RUNTIME", "1")
        with mod._sqlite_runtime_login(eng, monkeypatch) as url:
            assert url == eng.url.render_as_string(hide_password=False)
            assert url.startswith("sqlite:////") and Path(url.removeprefix("sqlite:///")).exists()
            assert "ERPCLAW_ALLOW_OWNER_RUNTIME" not in os.environ
        with mod._sqlite_other_database() as other:
            assert other != url and "_test" in other
            other_path = Path(other.removeprefix("sqlite:///"))
            assert other_path.exists() and other_path.parent == tmp_path
            other_eng = make_engine(other)
            try:
                with other_eng.connect() as conn:
                    assert conn.exec_driver_sql(
                        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").scalar_one() == 0
            finally:
                other_eng.dispose()
            assert other_path.exists()
        assert not other_path.exists()  # removed on exit, side files too
        mod.cli_urls(monkeypatch, eng, url)
        file_url = eng.url.render_as_string(hide_password=False)
        assert os.environ["ERPCLAW_DATABASE_URL"] == file_url
        assert os.environ["ERPCLAW_MIGRATION_URL"] == file_url
        assert os.environ["ERPCLAW_OWNER_DATABASE_URL"] == file_url
    finally:
        eng.dispose()
        mod._cleanup_sqlite_templates()


class _FakeMarker:
    def __init__(self, args=(), kwargs=None):
        self.args, self.kwargs = args, kwargs or {}


class _FakeItem:
    def __init__(self, path, marker=None):
        self.path, self._marker, self.added = path, marker, []

    def get_closest_marker(self, name):
        return self._marker if name == "postgres_only" else None

    def add_marker(self, marker):
        self.added.append(marker)


def _skip_reasons(item):
    return [m.kwargs["reason"] for m in item.added if m.name == "skip"]


def test_postgres_only_skip_hook_both_runs(tmp_path, monkeypatch):
    """A postgres_only mark or a listed file skips on SQLite with
    its category reason; items stay collected. On PostgreSQL the hook
    adds nothing, so the same ids run there."""
    marked = _FakeItem(tmp_path / "test_plain.py", _FakeMarker(kwargs={"reason": "roles and grants"}))
    granted = _FakeItem(ROOT / "tests" / "test_template_copy.py")
    plain = _FakeItem(tmp_path / "test_plain.py")
    items = [marked, granted, plain]
    mod = load_conftest(monkeypatch, tmp_path, file_books_run=True)
    mod.pytest_collection_modifyitems(None, None, items)
    assert len(items) == 3  # nothing removed: both runs hold the same ids
    assert _skip_reasons(marked) == ["postgres_only: roles and grants"]
    assert _skip_reasons(granted) == ["postgres_only: created databases"]
    assert _skip_reasons(plain) == []

    again = [_FakeItem(tmp_path / "test_plain.py", _FakeMarker(kwargs={"reason": "roles and grants"})),
             _FakeItem(ROOT / "tests" / "test_template_copy.py"),
             _FakeItem(tmp_path / "test_plain.py")]
    pg = load_conftest(monkeypatch, tmp_path, file_books_run=False)
    assert not pg.IS_SQLITE_RUN
    pg.pytest_collection_modifyitems(None, None, again)
    assert all(_skip_reasons(item) == [] for item in again)


def test_books_api_sqlite_trial_copy(tmp_path, monkeypatch):
    """Books on a file URL seeds one file, trials are
    WAL-safe copies opened through the file URL, and close leaves nothing.
    The PostgreSQL constructor keeps its shape (no connection is made)."""
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id
    from erpclaw_core.setup import create_own_books
    from tests.support.books import Books, server_url

    url = "sqlite:///" + str(tmp_path / "erpclaw_ot_test.db")
    monkeypatch.setenv("ERPCLAW_SQLITE_TEST_URL", url)
    monkeypatch.setenv("ERPCLAW_PG_TEST_URL", "postgresql://u:x@127.0.0.1/erpclaw_test")
    assert server_url() == url  # the file books variable wins when set

    books = Books(url)
    assert books.sqlite and books.admin is None
    try:
        seed = f"{books.prefix}_seed"
        books.create_database(seed)
        eng = books.open(seed)
        cid = create_own_books(eng, runtime_role=books.role)  # no role on SQLite
        eng.dispose()
        eng = books.open(seed)
        with eng.begin() as conn:
            conn.execute(m.party.insert().values(
                id=new_id(), company_id=cid, kind="customer", name="Trial Cust"))
        trial = books.trial(seed)
        try:
            with trial.engine.connect() as conn:
                assert conn.execute(select(m.party.c.name)).scalars().all() == ["Trial Cust"]
            assert trial.url.startswith("sqlite:////")
        finally:
            books.finish(trial)
        assert not (tmp_path / f"{trial.name}.db").exists()
        assert (tmp_path / f"{seed}.db").exists()
    finally:
        books.close()
    assert not list(tmp_path.glob("*.db*"))  # seed and trial both gone

    pg_books = Books("postgresql://u:x@127.0.0.1/erpclaw_test")
    assert not pg_books.sqlite and pg_books.role == f"{pg_books.prefix}_rt"
    pg_books.admin.dispose()
