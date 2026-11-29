"""books_update on empty older books records nothing; the later setup installs as fresh.

Books with no plugin_install row have had no company setup. The update's one rule gives no missing plugins
there, so the first company setup later installs the plugins as in a fresh install instead of skipping
records the update left switched off.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import books_update
from erpclaw_core import models as m


def _installs(engine) -> dict:
    with engine.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def test_update_on_empty_older_books_then_setup_matches_a_fresh_setup(engine, runtime_login):
    import sys
    from pathlib import Path

    from sqlalchemy.engine import make_url

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backup"))
    from backup_support import older_books
    from conftest import drop_everything, empty_books
    from erpclaw_core.setup import create_company

    older_books(engine, "0004", populated=False)
    role = make_url(runtime_login).username
    books_update.update(engine, role)
    with engine.connect() as conn:
        assert conn.execute(select(m.plugin_install.c.name)).all() == []
    create_company(engine, "Updated Co")
    got = sorted((r["name"], r["status"]) for r in _installs(engine).values())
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
