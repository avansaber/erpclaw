"""The books' tables and the backup's shape check.

books_tables names only the tables of the books' branches that their catalog holds. backup() refuses, before it
makes any folder, books at a revision this engine does not know and books that lack a table or a column this engine
reads from them; books whose tables and columns are this engine's are backed up as before, a branch behind or not.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from backup_support import older_books
from conftest import drop_everything
from erpclaw_core import backup as bk
from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_stock import tables as stock_tables

NEEDS_UPDATE = "These books need an update first. Back them up with backup_reflect.backup before the update."
NEWER = "These books are newer than this ERPClaw. Update ERPClaw first."
BINS = ("stock_bin", "stock_bin_stock")


def _stock_0007():
    path = Path(stock_tables.__file__).parent / "migrations" / "versions" / "stock_0007_bins.py"
    spec = importlib.util.spec_from_file_location("backup_shape_stock_0007", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def at_stock_0006(engine):
    """Books at core's head with the stock branch at stock_0006: before the bins and the bin columns."""
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "stock_0006")
    return engine


def _refused(engine, path: Path, message: str) -> None:
    with pytest.raises(bk.BackupRefused, match=f"^{re.escape(message)}$"):
        bk.backup(engine, path)
    assert not path.exists(), "a refused backup makes no folder"


@pytest.mark.postgres_only("migration history")
def test_books_tables_name_only_the_tables_the_books_hold(at_stock_0006):
    with at_stock_0006.connect() as conn:
        names = [t.name for t in bk.books_tables(conn)]
        present = set(inspect(conn).get_table_names())
    assert "stock_head" in names and "stock_voucher_line" in names
    assert not set(BINS) & set(names)
    assert set(names) <= present


def test_books_tables_at_the_heads_are_the_engines_tables_of_their_branches(engine):
    with engine.connect() as conn:
        assert [t.name for t in bk.books_tables(conn)] == [t.name for t in bk._tables(applied_revisions(conn))]


@pytest.mark.postgres_only("migration history")
def test_a_backup_of_books_at_stock_0006_is_refused(at_stock_0006, tmp_path):
    _refused(at_stock_0006, tmp_path / "b", NEEDS_UPDATE)


@pytest.mark.postgres_only("migration history")
def test_a_column_a_pending_migration_adds_refuses_the_backup(at_stock_0006, tmp_path):
    """The bin tables made, the bin columns of stock_voucher_line and stock_barcode not: every table is there,
    two columns this engine reads are not."""
    with at_stock_0006.begin() as conn:
        for statement in _stock_0007().DDL:
            conn.exec_driver_sql(statement)
    with at_stock_0006.connect() as conn:
        assert set(BINS) <= {t.name for t in bk.books_tables(conn)}
        assert "bin_id" not in {c["name"] for c in inspect(conn).get_columns("stock_voucher_line")}
    _refused(at_stock_0006, tmp_path / "b", NEEDS_UPDATE)


def test_a_missing_install_record_version_refuses_the_backup(engine, tmp_path):
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE plugin_install DROP COLUMN version")
    _refused(engine, tmp_path / "b", NEEDS_UPDATE)


@pytest.mark.postgres_only("migration history")
def test_books_at_an_older_core_revision_are_refused(engine, tmp_path):
    older_books(engine)
    _refused(engine, tmp_path / "b", NEEDS_UPDATE)


@pytest.mark.parametrize("branch", ["core", "stock"])
def test_books_newer_than_this_engine_are_refused(engine, tmp_path, branch):
    with engine.begin() as conn:
        rows = applied_revisions(conn)
        head = core_head() if branch == "core" else next(r for r in rows if r.startswith("stock_"))
        conn.execute(text("UPDATE alembic_version SET version_num = :new WHERE version_num = :old"),
                     {"new": "0999" if branch == "core" else "stock_0999", "old": head})
    _refused(engine, tmp_path / "b", NEWER)


def test_a_branch_behind_with_the_engines_tables_and_columns_is_backed_up(engine, tmp_path):
    """Manufacturing's version row set back to its first revision while its tables and columns stay this engine's:
    the books stay this engine's shape, and the backup is taken as before (restore then asks for an upgrade)."""
    with engine.begin() as conn:
        head = next(r for r in applied_revisions(conn) if r.startswith("mfg_"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'mfg_0001_bom' WHERE version_num = :head"),
                     {"head": head})
        assert "mfg_0001_bom" in applied_revisions(conn)
    manifest = bk.backup(engine, tmp_path / "b")
    assert "mfg_bom_rev" in manifest["tables"]
    versions = (tmp_path / "b" / "tables" / "alembic_version.jsonl").read_text().splitlines()
    assert {"version_num": "mfg_0001_bom"} in [json.loads(line) for line in versions]
