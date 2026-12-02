"""The template copy of the test books.

With the default switch the `engine` fixture and `empty_books()` come from
template databases, with the same database name. With
`ERPCLAW_TEST_TEMPLATE=0` they use today's way (drop and rebuild).
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

import conftest
from conftest import PG_URL, empty_books

CONFTEST = Path(conftest.__file__).resolve()
GROUPS = ["1000", "2000", "3000", "4000", "5000", "6000"]


def _expected_db() -> str:
    return make_url(PG_URL).database


def test_empty_books_keeps_the_same_name_and_is_empty():
    eng = empty_books()
    try:
        with eng.connect() as conn:
            assert conn.exec_driver_sql("SELECT current_database()").scalar() == _expected_db()
        assert inspect(eng).get_table_names() == []
    finally:
        eng.dispose()


def test_engine_keeps_the_same_name_and_has_demo_books(engine):
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT current_database()").scalar() == _expected_db()
        assert "company" in inspect(engine).get_table_names()
        assert conn.exec_driver_sql(
            "SELECT name FROM company WHERE name = 'Stark Manufacturing'").scalar() == "Stark Manufacturing"
        assert conn.exec_driver_sql(
            "SELECT mark FROM erpclaw_books WHERE mark = 'erpclaw-demo-books'").scalar() == "erpclaw-demo-books"


def test_templates_exist_with_connections_closed_when_enabled(engine):
    """With the default switch the three templates exist and refuse sessions."""
    if not conftest._TEST_TEMPLATES:
        assert conftest._TEMPLATE_NAMES == {}
        return
    assert set(conftest._TEMPLATE_NAMES) == {"empty", "own", "demo"}
    admin = create_engine(make_url(PG_URL).set(database="postgres"),
                          isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            for tname in conftest._TEMPLATE_NAMES.values():
                assert tname.endswith("_test")
                row = conn.exec_driver_sql(
                    "SELECT datallowconn FROM pg_database WHERE datname = %(n)s", {"n": tname}).first()
                assert row is not None, tname
                assert row[0] is False, tname
    finally:
        admin.dispose()


def _own_books_shape(eng) -> None:
    """One pending company with the 6 group accounts, its chain head and marks."""
    with eng.connect() as conn:
        rows = conn.exec_driver_sql("SELECT status, name FROM company").all()
        assert len(rows) == 1 and rows[0][0] == "pending" and rows[0][1] is None
        numbers = sorted(conn.exec_driver_sql("SELECT number FROM account WHERE is_group").scalars().all())
        assert numbers == GROUPS
        assert conn.exec_driver_sql("SELECT count(*) FROM posting_chain_head").scalar() == 1
        assert conn.exec_driver_sql("SELECT count(*) FROM books_identity WHERE id = 1").scalar() == 1
        assert conn.exec_driver_sql(
            "SELECT mark FROM erpclaw_books WHERE mark = 'erpclaw-engine-books-v1'").scalar() == \
            "erpclaw-engine-books-v1"


def test_own_books_match_between_template_and_direct_build(engine):
    """The own template holds what empty_books() then create_own_books() gives."""
    from erpclaw_core.db import make_engine as core_make_engine

    if not conftest._TEST_TEMPLATES:
        eng = empty_books()
        try:
            from erpclaw_core.setup import create_own_books

            create_own_books(eng)
            _own_books_shape(eng)
        finally:
            from conftest import drop_everything

            drop_everything(eng)
            eng.dispose()
        return
    template = conftest._TEMPLATE_NAMES["own"]
    scratch = f"erpclaw_tplcheck_{secrets.token_hex(4)}_test"
    admin = create_engine(make_url(PG_URL).set(database="postgres"),
                          isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{scratch}" TEMPLATE "{template}"')
        eng = core_make_engine(make_url(PG_URL).set(database=scratch).render_as_string(hide_password=False))
        try:
            _own_books_shape(eng)
        finally:
            eng.dispose()
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)')
        admin.dispose()


def _switch_in_child(value: str | None) -> str:
    env = dict(os.environ)
    for key in ("ERPCLAW_LOCKS_HELD", "GITHUB_ACTIONS", "ERPCLAW_TEST_DB_PER_RUN"):
        env.pop(key, None)
    env["ERPCLAW_PG_TEST_URL"] = PG_URL
    env["ERPCLAW_TEST_DB_PRIVATE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if value is None:
        env.pop("ERPCLAW_TEST_TEMPLATE", None)
    else:
        env["ERPCLAW_TEST_TEMPLATE"] = value
    script = (f"import importlib.util\n"
              f"spec = importlib.util.spec_from_file_location('tpl_conftest', {str(CONFTEST)!r})\n"
              f"conf = importlib.util.module_from_spec(spec)\n"
              f"spec.loader.exec_module(conf)\n"
              f"print(conf._TEST_TEMPLATES)\n")
    result = subprocess.run([sys.executable, "-c", script], env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def test_template_switch_reads_the_environment():
    assert _switch_in_child(None) == "True"
    assert _switch_in_child("1") == "True"
    assert _switch_in_child("0") == "False"
    assert conftest._TEST_TEMPLATES == (os.environ.get("ERPCLAW_TEST_TEMPLATE", "1") != "0")
