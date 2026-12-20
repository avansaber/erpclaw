"""Refusals for demo books that record apps missing from this engine."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from erpclaw_core import backup as bk, books_update, models
from erpclaw_core.common import now
from erpclaw_core.db import read_only
from erpclaw_core.migrate import core_head
from erpclaw_core.plugins import REGISTRY, BooksRefused, check_books

MESSAGE = "These books use the app archived_notes 1.2.3, which this engine does not have."


@pytest.fixture
def books_with_missing_apps(engine):
    with engine.begin() as conn:
        for name, version, status in (("retired_notes", "2.0.0", "installed"),
                                      ("archived_notes", "1.2.3", "disabled")):
            assert name not in REGISTRY.plugins
            conn.execute(models.plugin_install.insert().values(
                name=name, version=version, kind="business-module", installed_at=now(),
                manifest_digest="0" * 64, artifact_digest="0" * 64, after_core_revision=core_head(),
                status=status,
            ))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:revision)"),
                         {"revision": f"{name}_0001"})
    return engine


def test_books_that_use_an_app_this_engine_lacks_name_it(books_with_missing_apps, tmp_path):
    """1. Backup names the first missing app by name, even when it is switched off."""
    path = tmp_path / "backup"
    with pytest.raises(bk.BackupRefused) as refused:
        bk.backup(books_with_missing_apps, path)
    assert not path.exists()
    assert str(refused.value) == MESSAGE


def test_the_three_places_say_the_same_words(books_with_missing_apps, tmp_path):
    """2. Backup, opening books and update preflight give the same refusal."""
    with pytest.raises(bk.BackupRefused) as backup_refusal:
        bk.backup(books_with_missing_apps, tmp_path / "backup")
    with read_only(books_with_missing_apps) as conn:
        with pytest.raises(BooksRefused) as open_refusal:
            check_books(conn)
        with pytest.raises(BooksRefused) as update_refusal:
            books_update._preflight(conn)
    assert str(backup_refusal.value) == str(open_refusal.value) == str(update_refusal.value) == MESSAGE
