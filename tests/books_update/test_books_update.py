"""Bring existing books up to the installed engine (owner command)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import Column, String, Table, inspect, select, text
from sqlalchemy.engine import make_url


from tests.support.books import picture  # noqa: E402
from tests.support.own_books import engine  # noqa: E402,F401  (updates run on a copy of file books)

from conftest import cli_urls  # noqa: E402
from erpclaw_core import books_update, dialect, migrate  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.db import READ, metadata  # noqa: E402
from erpclaw_core.plugins import (  # noqa: E402
    REGISTRY,
    BooksRefused,
    _branch_ids,
    check_installed,
    install_into,
)
from test_plugins import plug  # noqa: E402

EXTRA_0001 = '''"""extra base"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0001'
down_revision = None
branch_labels = ('extra',)
depends_on = None
creates = ('extra_thing',)


def upgrade() -> None:
    op.create_table('extra_thing', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    raise NotImplementedError
'''

EXTRA_0002 = '''"""extra adds a nullable column"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0002'
down_revision = 'extra_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('extra_thing', sa.Column('note', sa.String(length=40), nullable=True))


def downgrade() -> None:
    raise NotImplementedError
'''

EXTRA_0002_FAIL = '''"""extra fails"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0002'
down_revision = 'extra_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    raise RuntimeError("boom")


def downgrade() -> None:
    raise NotImplementedError
'''


@pytest.fixture
def extra_installed(engine, tmp_path, monkeypatch):
    branch = tmp_path / "extra_branch"
    branch.mkdir()
    (branch / "extra_0001.py").write_text(EXTRA_0001)
    table = Table("extra_thing", metadata, Column("id", String(36), primary_key=True),
                  info={"owner": "extra", "runtime": READ})
    p = plug("extra", owned_tables=["extra_thing"], migrations=branch, after_core_revision="0004")
    monkeypatch.setitem(REGISTRY.plugins, "extra", p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra"])
    with engine.begin() as conn:
        install_into(conn, p)
    _branch_ids.cache_clear()
    yield p
    metadata.remove(table)
    _branch_ids.cache_clear()


def _role(runtime_login: str) -> str:
    return make_url(runtime_login).username


def _audit_count(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.audit_log)).all())


def _versions(engine) -> list[str]:
    with engine.connect() as conn:
        return sorted(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())


def _installs(engine) -> dict:
    with engine.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def test_up_to_date_touches_nothing(engine, runtime_login, monkeypatch, capsys):
    before_picture = picture(engine)
    before_audit = _audit_count(engine)
    role = _role(runtime_login)
    assert books_update.update(engine, role) == {"updated": False}
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 0
    out, err = capsys.readouterr()
    assert out == "Books are already up to date.\n" and err == ""
    assert picture(engine) == before_picture
    assert _audit_count(engine) == before_audit


def test_code_only_change_refreshes_the_record(engine, runtime_login):
    from erpclaw_core.common import now  # noqa: F401
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "sales")
                     .values(artifact_digest="0" * 20))
    with pytest.raises(BooksRefused) as caught:
        check_installed(engine)
    assert "Run `erpclaw-books-update` as the owner to update these books." in str(caught.value)
    head = migrate.core_head()
    role = _role(runtime_login)
    result = books_update.update(engine, role)
    assert result["updated"] is True
    assert result["core"] == [head, head]
    check_installed(engine)
    if dialect.is_sqlite(engine):
        assert dialect.previous_books_path(Path(engine.url.database)).exists()
    rows = _installs(engine)
    sales = REGISTRY.plugins["sales"]
    assert (rows["sales"]["version"], rows["sales"]["manifest_digest"],
            rows["sales"]["artifact_digest"], rows["sales"]["after_core_revision"]) == (
        sales.version, sales.manifest.digest(), sales.artifact_digest,
        sales.manifest.after_core_revision)
    with engine.connect() as conn:
        found = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "update_books")).mappings().all()
        companies = conn.execute(select(m.company.c.id)).all()
    assert len(found) == len(companies) == 1
    detail = json.loads(found[0]["detail"])
    assert detail["from_core"] == detail["to_core"] == head
    assert found[0]["document_type"] == "books"


@pytest.mark.postgres_only("migration history")
def test_new_migration_plus_new_code(engine, runtime_login, monkeypatch, capsys, extra_installed):
    branch = extra_installed.migrations
    (branch / "extra_0002.py").write_text(EXTRA_0002)
    bumped = plug("extra", version="1.0.1", owned_tables=["extra_thing"], migrations=branch,
                  after_core_revision="0004")
    monkeypatch.setitem(REGISTRY.plugins, "extra", bumped)
    _branch_ids.cache_clear()
    with pytest.raises(BooksRefused) as caught:
        check_installed(engine)
    assert "Run `erpclaw-books-update` as the owner to update these books." in str(caught.value)
    cli_urls(monkeypatch, engine, runtime_login)
    head = migrate.core_head()
    assert books_update.main([]) == 0
    out, err = capsys.readouterr()
    assert out == f"Books are now up to date: core {head} to {head}.\n" and err == ""
    check_installed(engine)
    assert "extra_0002" in _versions(engine)
    assert "note" in {c["name"] for c in inspect(engine).get_columns("extra_thing")}
    rows = _installs(engine)
    assert rows["extra"]["version"] == "1.0.1"
    assert (rows["extra"]["manifest_digest"], rows["extra"]["artifact_digest"]) == (
        bumped.manifest.digest(), bumped.artifact_digest)
    with engine.connect() as conn:
        found = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "update_books")).mappings().all()
    assert len(found) == 1
    detail = json.loads(found[0]["detail"])
    assert detail["plugins"]["extra"] == ["extra_0001", "extra_0002"]


@pytest.mark.postgres_only("migration history")
def test_failing_migration_rolls_everything_back(engine, runtime_login, monkeypatch, capsys,
                                                 extra_installed):
    (extra_installed.migrations / "extra_0002.py").write_text(EXTRA_0002_FAIL)
    _branch_ids.cache_clear()
    before_versions = _versions(engine)
    before_installs = _installs(engine)
    before_picture = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.endswith("Nothing was changed.\n") and err.count("\n") == 1
    assert _versions(engine) == before_versions
    assert _installs(engine) == before_installs
    assert picture(engine) == before_picture


def test_missing_plugin_refuses_before_any_write(engine, runtime_login, monkeypatch, capsys):
    from erpclaw_core.common import now

    head = migrate.core_head()
    with engine.begin() as conn:
        conn.execute(m.plugin_install.insert().values(
            name="ghost", version="1.0.0", kind="business-module", installed_at=now(),
            manifest_digest="0" * 64, artifact_digest="0" * 64, after_core_revision=head,
            status="installed"))
    before_picture = picture(engine)
    before_installs = _installs(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == ("These books use the app ghost 1.0.0, which this engine does not have. "
                   "Nothing was changed.\n")
    assert picture(engine) == before_picture
    assert _installs(engine) == before_installs


def test_missing_history_refuses_before_any_write(engine, runtime_login, monkeypatch, capsys):
    from erpclaw_core.migrate import branch_scripts

    sales_head = next(sc.revision for sc in branch_scripts(REGISTRY.plugins["sales"].migrations)
                      if sc.is_head)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version WHERE version_num = :v"), {"v": sales_head})
    before_picture = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == ("These books have tables for app sales, but their migration history for that "
                   "app is missing, so the engine cannot update them. "
                   "Nothing was changed.\n")
    assert picture(engine) == before_picture


def test_recorded_version_above_installed_refuses_as_newer(engine, runtime_login, monkeypatch, capsys):
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "sales")
                     .values(version="999.0.0"))
    before_picture = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == ("These books are newer than this engine. Update the engine first. "
                                 "Nothing was changed.\n")
    assert picture(engine) == before_picture


def test_bogus_core_row_refuses_as_newer(engine, runtime_login, monkeypatch, capsys):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('9999')"))
    before_picture = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == ("These books are newer than this engine. Update the engine first. "
                                 "Nothing was changed.\n")
    assert picture(engine) == before_picture


def test_books_with_no_core_history_refuse(engine, runtime_login, monkeypatch, capsys):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version WHERE version_num = :v"),
                     {"v": migrate.core_head()})
    before_picture = picture(engine)
    cli_urls(monkeypatch, engine, runtime_login)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == ("These books have no core migration history; they cannot be updated "
                                 "automatically. Nothing was changed.\n")
    assert picture(engine) == before_picture


@pytest.mark.postgres_only("roles and grants")
def test_runtime_role_at_the_url_gate_refuses(engine, runtime_login, monkeypatch, capsys):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", runtime_login)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", runtime_login)
    before_picture = picture(engine)
    assert books_update.main([]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "different roles" in err and err.endswith("Nothing was changed.\n")
    assert picture(engine) == before_picture


def test_help_and_bad_arguments(capsys):
    assert books_update.main(["--help"]) == 0
    out, err = capsys.readouterr()
    assert "usage: erpclaw-books-update" in out and "stop the books server" in out and err == ""
    assert books_update.main(["--foo"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "usage: erpclaw-books-update" in err
