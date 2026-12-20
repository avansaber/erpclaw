"""A restored backup records the engine's new plugins, switched off, by the update's one rule.

A loaded plugin the books never recorded gets its branch migrated to head and its record switched off,
through books_update._missing_plugins, in dependency order -- the same state as the same books after
books_update.update. A real mail sender stays unrecorded, as after an update. Empty books (no install row)
are left to the company setup, which installs the plugins as in a fresh install.
"""
from __future__ import annotations

import pytest
from sqlalchemy import Column, String, Table, select, text
from sqlalchemy.engine import make_url

from backup_support import older_books, open_target, pg_new, snapshot, upgradeable_books  # noqa: F401
from erpclaw_core import backup_reflect as br, door, restore_upgrade as ru
from erpclaw_core import models as m
from erpclaw_core.db import READ, metadata
from erpclaw_core.migrate import applied_revisions, core_head
from erpclaw_core.plugins import REGISTRY, _branch_ids, check_installed
from test_backup_reflect import books  # noqa: F401
from test_plugins import plug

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


def _installs(engine) -> dict:
    """The install records with the columns these books have (older books lack the columns later revisions add)."""
    with engine.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(text("SELECT * FROM plugin_install")).mappings()}


@pytest.mark.postgres_only("created databases")
def test_restore_records_a_missing_plugin_switched_off_and_offers_it(engine, tmp_path, pg_new,
                                                                     monkeypatch):
    """One plugin fewer than the engine: after the restore it is recorded off, its branch at head."""
    br.backup(engine, tmp_path / "b")
    branch = tmp_path / "extra_branch"
    branch.mkdir()
    (branch / "extra_0001.py").write_text(EXTRA_0001)
    table = Table("extra_thing", metadata, Column("id", String(36), primary_key=True),
                  info={"owner": "extra", "runtime": READ})
    p = plug("extra", owned_tables=["extra_thing"], migrations=branch, after_core_revision="0004")
    monkeypatch.setitem(REGISTRY.plugins, "extra", p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra"])
    _branch_ids.cache_clear()
    try:
        assert "extra" not in _installs(engine)
        target = pg_new()
        result = ru.restore(tmp_path / "b", target)
        assert result.migrated.plugins["extra"] == "extra_0001"
        restored = open_target(target)
        try:
            check_installed(restored)
            rows = _installs(restored)
            assert rows["extra"]["status"] == "disabled"
            assert (rows["extra"]["version"], rows["extra"]["manifest_digest"],
                    rows["extra"]["artifact_digest"], rows["extra"]["after_core_revision"]) == (
                p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)
            with restored.connect() as conn:
                assert "extra_0001" in applied_revisions(conn)
            owner = door.person(restored)
            offered = door.tools(restored, owner)
            switch = next(t for t in offered if t["function"]["name"] == "switch_on_plugin")
            assert "extra" in switch["function"]["parameters"]["properties"]["plugin"]["enum"]
            card = door.act(restored, "switch_on_plugin", {"plugin": "extra"}, owner)
            assert card["kind"] == "card", card
            posted = door.approve(restored, card["card_id"], card["digest"], owner)
            assert posted["kind"] == "posted", posted
            assert _installs(restored)["extra"]["status"] == "installed"
        finally:
            restored.dispose()
    finally:
        metadata.remove(table)
        _branch_ids.cache_clear()


@pytest.mark.postgres_only("created databases")
def test_restore_leaves_a_real_mail_sender_unrecorded(engine, tmp_path, pg_new):
    """A plugin with the send_message slot stays unrecorded after a restore, as after an update."""
    upgradeable_books(engine, "0011", "sales_0001")
    assert "email" not in _installs(engine)
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    ru.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        check_installed(restored)
        rows = _installs(restored)
        assert "email" not in rows
        assert rows["sales"]["status"] == "installed"
    finally:
        restored.dispose()


@pytest.mark.postgres_only("created databases")
def test_restore_of_an_empty_older_backup_then_setup_matches_a_fresh_setup(engine, tmp_path, pg_new):
    """Empty books hold no install row, so nothing is missing: the later company setup installs as fresh."""
    from conftest import drop_everything, empty_books
    from erpclaw_core.setup import create_company

    older_books(engine, "0004", populated=False)
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    ru.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        with restored.connect() as conn:
            assert conn.execute(select(m.plugin_install.c.name)).all() == []
            assert applied_revisions(conn) == {core_head(), br.chains()[1]["sales"][0]}
        create_company(restored, "Restored Co")
        got = sorted((r["name"], r["status"]) for r in _installs(restored).values())
    finally:
        restored.dispose()
    drop_everything(engine)
    fresh = empty_books()
    try:
        create_company(fresh, "Fresh Co")
        want = sorted((r["name"], r["status"]) for r in _installs(fresh).values())
    finally:
        drop_everything(fresh)
        fresh.dispose()
    assert got == want
    assert ("sales", "installed") in got
