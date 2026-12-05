"""Books made before the plugin gain its tables through the update, still off; switching on flips the record."""
from __future__ import annotations

from sqlalchemy import inspect, select
from sqlalchemy.engine import make_url

from erpclaw_core import books_update
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.migrate import applied_revisions
from erpclaw_core.plugins import REGISTRY, enable_plugin
from support.books import changed, picture

from feeds_support import TABLES


def _recorded(conn):
    return {r["name"]: r["status"] for r in conn.execute(select(m.plugin_install)).mappings()}


def test_books_made_before_gain_the_tables_off_then_switch_on(engine, runtime_login, monkeypatch):
    from conftest import drop_everything

    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "bank_feeds"])
    setup.create_company(engine, "Before Co")
    monkeypatch.setattr(REGISTRY, "order", order)
    with engine.connect() as conn:
        assert not (set(inspect(conn).get_table_names()) & set(TABLES))
        assert "bank_feeds" not in _recorded(conn)
    role = make_url(runtime_login).username
    out = books_update.update(engine, role)
    assert out["updated"] is True
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert all(name in names for name in TABLES)
        assert "bank_feeds_0001" in applied_revisions(conn)
        assert _recorded(conn)["bank_feeds"] == "disabled"
    before = picture(engine)
    for name in TABLES:
        assert before[name] == {}, name
    with engine.begin() as conn:
        enable_plugin(conn, "bank_feeds")
    after = picture(engine)
    diff = changed(before, after)
    assert set(diff) == {"plugin_install"}
    assert diff["plugin_install"]["added"] == [] and diff["plugin_install"]["removed"] == []
    [row] = diff["plugin_install"]["changed"]
    assert row["name"] == "bank_feeds" and row["status"] == "installed"
    for name in TABLES:
        assert after[name] == {}, name
