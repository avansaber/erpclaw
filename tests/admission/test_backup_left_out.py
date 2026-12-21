"""A backup of books that use an app left out at the start, since its files failed their check, names the app, what
failed and the way out, in the words the books check says."""
from __future__ import annotations

import pytest
from sqlalchemy.engine import make_url

from erpclaw_core import backup as bk, backup_reflect, books_update, plugins

from approved import engine_url, loading, plant_approval, plant_folder  # tests/admission is on the path
from wheels import NAME, VERSION


@pytest.mark.postgres_only("outside apps")
def test_the_backup_names_an_app_whose_changed_files_left_it_out(engine, runtime_login, tmp_path, monkeypatch):
    root, folder, fields, *_ = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with loading(monkeypatch, root, engine_url(engine)):
        books_update.update(engine, make_url(runtime_login).username)  # the app's record and its branch
    changed = next(folder.rglob("*.py"))
    changed.write_bytes(changed.read_bytes() + b"# changed\n")

    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins
        kept = plugins._failed_apps[(NAME, VERSION)]
        with pytest.raises(bk.BackupRefused) as refused:
            backup_reflect.backup(engine, tmp_path / "backup")
        with engine.connect() as conn:
            with pytest.raises(plugins.BooksRefused) as at_open:
                plugins.check_books(conn)
    words = str(refused.value)
    assert f"the app {NAME} {VERSION}" in words and kept in words and "put it back as it was approved" in words
    assert words == str(at_open.value)
    assert not (tmp_path / "backup").exists()
