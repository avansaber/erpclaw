"""The owner makes the books with one command, not a Python block."""
from __future__ import annotations

import re
import secrets as random
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from conftest import PG_URL, cli_urls
from erpclaw_core import books_create
from erpclaw_core import models as m
from tests.support.books import picture
import pytest


def test_help_and_bad_arguments(capsys):
    assert books_create.main(["--help"]) == 0
    out, err = capsys.readouterr()
    assert "usage: erpclaw-books-create" in out and err == ""
    assert books_create.main(["--foo"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "usage: erpclaw-books-create" in err


@pytest.mark.postgres_only("roles and grants")
def test_same_role_gate_refuses(other_database, monkeypatch, capsys):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", other_database)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", other_database)
    assert books_create.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "different roles" in err and err.endswith("Nothing was changed.\n")


@pytest.mark.postgres_only("roles and grants")
def test_create_on_empty_database_then_refuses_a_second_run(other_database, monkeypatch, capsys):
    from erpclaw_core.grants import privilege_differences
    from erpclaw_core.plugins import REGISTRY

    role, password = f"erpclaw_rt_{random.token_hex(4)}", random.token_hex(16)
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        target = create_engine(other_database)
        try:
            monkeypatch.setenv("ERPCLAW_DATABASE_URL", make_url(other_database).set(
                username=role, password=password).render_as_string(hide_password=False))
            monkeypatch.setenv("ERPCLAW_MIGRATION_URL", other_database)
            assert books_create.main([]) == 0
            out, err = capsys.readouterr()
            assert err == ""
            match = re.fullmatch(r"books made, company ([0-9a-f-]{36})\n", out)
            assert match, out
            with target.connect() as conn:
                row = conn.execute(select(m.company.c.id, m.company.c.status)).one()
                assert row.id == match.group(1) and row.status == "pending"
                assert privilege_differences(conn, role) == []
                recorded = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
                assert set(recorded) == set(REGISTRY.order) - {"core"}
                sales = REGISTRY.plugins["sales"]
                assert recorded["sales"]["manifest_digest"] == sales.manifest.digest()
                assert recorded["sales"]["artifact_digest"] == sales.artifact_digest
                assert recorded["sales"]["status"] == "installed"
            assert books_create.main([]) == 1
            out, err = capsys.readouterr()
            assert out == "" and err == "These books already exist. Nothing was changed.\n"
        finally:
            target.dispose()
    finally:
        cleanup = create_engine(other_database)
        try:
            with cleanup.begin() as conn:
                conn.exec_driver_sql(f"DROP OWNED BY {role}")
        finally:
            cleanup.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        admin.dispose()


def test_create_on_books_with_a_company_refuses_and_changes_nothing(engine, runtime_login,
                                                                   monkeypatch, capsys):
    before = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_create.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == "These books already exist. Nothing was changed.\n"
    assert picture(engine) == before


def test_readme_makes_books_with_the_command():
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text()
    assert "uv run erpclaw-books-create" in readme
    assert "erpclaw grants" not in readme
    step = readme.split("## 3. Make the books")[1].split("## 4.")[0]
    assert "create_own_books" not in step
