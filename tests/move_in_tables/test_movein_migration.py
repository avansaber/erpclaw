"""The move-in branch migrates on new books and on books made before it."""
from __future__ import annotations

from sqlalchemy import inspect, select
from sqlalchemy.engine import make_url

from erpclaw_core import books_update
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.db import metadata
from erpclaw_core.migrate import applied_revisions
from erpclaw_core.plugins import REGISTRY

TABLES = ("movein_batch", "movein_row", "movein_signoff")


def _recorded(conn):
    return {r["name"]: r["status"] for r in conn.execute(select(m.plugin_install)).mappings()}


def test_new_books_hold_the_tables_at_head(engine):
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert all(name in names for name in TABLES)
        assert "move_in_0001" in applied_revisions(conn)
        assert _recorded(conn)["move_in"] == "installed"
    assert all(name in metadata.tables for name in TABLES)


def test_books_made_before_gain_the_tables_through_the_update(engine, runtime_login, monkeypatch):
    from conftest import drop_everything

    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "move_in"])
    setup.create_company(engine, "Before Co")
    monkeypatch.setattr(REGISTRY, "order", order)
    with engine.connect() as conn:
        assert not (set(inspect(conn).get_table_names()) & set(TABLES))
        assert "move_in" not in _recorded(conn)
    role = make_url(runtime_login).username
    out = books_update.update(engine, role)
    assert out["updated"] is True
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert all(name in names for name in TABLES)
        assert "move_in_0001" in applied_revisions(conn)
        assert _recorded(conn)["move_in"] == "disabled"
