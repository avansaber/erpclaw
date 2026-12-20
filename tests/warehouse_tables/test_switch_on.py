"""Switching the warehouse plugin on, in new books and in books made before it.

New books record it switched off, with its tables already made; an approved card switches it on. Books made
before it gain its branch and the switched-off record from the books update, and the same card switches it on
afterwards.
"""
from __future__ import annotations

from sqlalchemy import inspect, select, text

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, books_update, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.plugins import REGISTRY, check_installed, enable_plugin
import pytest


def _installs(eng) -> dict:
    with eng.connect() as conn:
        return {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}


def test_new_books_record_warehouse_switched_off_with_its_tables():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        rows = _installs(eng)
        assert rows["warehouse"]["status"] == "disabled"
        assert rows["warehouse"]["after_core_revision"] == "0026"
        with eng.connect() as conn:
            names = set(inspect(conn).get_table_names())
            assert {"warehouse_pick", "warehouse_pick_line", "warehouse_package",
                    "warehouse_package_line"} <= names
            versions = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
            assert "warehouse_0001" in versions
        check_installed(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def test_switch_on_card_switches_warehouse_on():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Harbor Tools", "currency": "USD", "fiscal_year_start_month": 1,
                                  "date_order": "MDY", "time_zone": "UTC"})
        assert card.status == "card", (card.status, card.text)
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        card = approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "warehouse"})
        assert card.status == "card", (card.status, card.text)
        assert card.card["title"] == "Switch on the Warehouse app"
        assert ["Adds", "Bins, pick lists, packing and labels in a warehouse."] in card.card["lines"]
        out = approvals.approve(eng, card.approval_id, card.digest)
        assert out.status == "committed", (out.status, out.text)
        assert out.text == "The Warehouse app is on."
        assert out.data == {"plugin": "warehouse", "status": "on"}
        assert _installs(eng)["warehouse"]["status"] == "installed"
        check_installed(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.mark.postgres_only("migration history")
def test_books_made_before_gain_warehouse_switched_off_from_the_update(engine, runtime_login):
    from sqlalchemy.engine import make_url

    from erpclaw_core.migrate import applied_revisions

    assert _installs(engine)["warehouse"]["status"] == "installed"  # the demo books switch all on
    with engine.begin() as conn:  # books from before the plugin: no tables, no function, no record, no version
        conn.exec_driver_sql("DROP TABLE warehouse_package_line, warehouse_package, warehouse_pick_line, "
                             "warehouse_pick")
        conn.exec_driver_sql("DROP FUNCTION erpclaw_warehouse_refuse()")
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == "warehouse"))
        conn.execute(text("DELETE FROM alembic_version WHERE version_num = 'warehouse_0001'"))
    with engine.connect() as conn:
        assert "warehouse" not in _installs(engine)
        assert "warehouse_0001" not in applied_revisions(conn)
        assert "warehouse_pick" not in inspect(conn).get_table_names()
    role = make_url(runtime_login).username
    result = books_update.update(engine, role)
    assert result["updated"] is True
    assert result["plugins"]["warehouse"] == [None, "warehouse_0001"]
    rows = _installs(engine)
    assert rows["warehouse"]["status"] == "disabled"
    plugin = REGISTRY.plugins["warehouse"]
    assert (rows["warehouse"]["version"], rows["warehouse"]["manifest_digest"],
            rows["warehouse"]["artifact_digest"], rows["warehouse"]["after_core_revision"]) == (
        plugin.version, plugin.manifest.digest(), plugin.artifact_digest,
        plugin.manifest.after_core_revision)
    with engine.connect() as conn:
        assert "warehouse_0001" in applied_revisions(conn)
        assert {"warehouse_pick", "warehouse_pick_line", "warehouse_package",
                "warehouse_package_line"} <= set(inspect(conn).get_table_names())
    check_installed(engine)
    owner = door.person(engine)
    tools = {t["function"]["name"]: t for t in door.tools(engine, owner)}
    prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
    assert "warehouse" in prop["enum"]
    with engine.begin() as conn:
        enable_plugin(conn, "warehouse")
    assert _installs(engine)["warehouse"]["status"] == "installed"
    tools = {t["function"]["name"]: t for t in door.tools(engine, owner)}
    prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
    assert "warehouse" not in prop["enum"]
    check_installed(engine)
