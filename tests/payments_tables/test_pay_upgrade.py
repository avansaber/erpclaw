"""Older books gain the payments tables through backup, restore and the branch upgrade."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backup"))

import pytest
from sqlalchemy import text

from backup_support import open_target, pg_new, snapshot  # noqa: F401
from conftest import drop_everything, empty_books


@pytest.fixture(scope="module", autouse=True)
def _tables():
    from pay_support import drop_tables, ensure_tables

    ensure_tables()
    yield
    drop_tables()


@pytest.mark.postgres_only("migration history")
def test_restore_then_branch_upgrade_keeps_rows_and_adds_tables(engine, tmp_path, pg_new):
    from erpclaw_core import backup_reflect as br, restore_upgrade as ru
    from pay_support import TABLES, upgrade_payments

    br.backup(engine, tmp_path / "grown")
    before = snapshot(engine)
    assert before["posting"] and before["ledger_entry"]
    target = pg_new()
    ru.restore(tmp_path / "grown", target)
    restored = open_target(target)
    try:
        with restored.begin() as conn:
            upgrade_payments(conn)
        after = snapshot(restored)
        for name, rows in before.items():
            if name in ("alembic_version", "plugin_install"):
                continue
            assert len(after[name]) == len(rows), name
        for name in TABLES:
            assert after[name] == []
            assert restored.dialect.name == "postgresql"
        with restored.connect() as conn:
            # The branch's head: the revisions after the base make no table.
            assert conn.execute(text(
                "SELECT count(*) FROM alembic_version WHERE version_num = 'payments_0005'")).scalar_one() == 1
    finally:
        restored.dispose()
    assert snapshot(engine) == before


@pytest.mark.postgres_only("migration history")
def test_empty_books_upgrade_to_branch_head(engine, tmp_path, pg_new):
    from erpclaw_core import backup_reflect as br, restore_upgrade as ru
    from erpclaw_core import setup
    from pay_support import TABLES, upgrade_payments

    blank = empty_books()
    try:
        setup.create_company(blank, "Upgrade Empty Co")
        br.backup(blank, tmp_path / "empty-grown")
        target = pg_new()
        ru.restore(tmp_path / "empty-grown", target)
        restored = open_target(target)
        try:
            with restored.begin() as conn:
                upgrade_payments(conn)
            with restored.connect() as conn:
                for name in TABLES:
                    assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar_one() == 0
        finally:
            restored.dispose()
    finally:
        drop_everything(blank)
        blank.dispose()
