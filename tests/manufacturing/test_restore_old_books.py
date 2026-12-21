"""A backup from before stock kept lots and manufacturing kept time logs restores with its finished work orders: the
apps' migrations run as an update runs them, an app after the apps it depends on."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import MetaData, select, text

from conftest import drop_everything
from erpclaw_core import backup_reflect as br, restore_upgrade as ru
from erpclaw_core.migrate import CORE_TABLES, applied_revisions, upgrade
from erpclaw_core.plugins import REGISTRY, check_installed

from work_order_books import D, Shop  # tests/manufacturing is on the path

_SUPPORT = importlib.util.spec_from_file_location(
    "old_books_backup_support", Path(__file__).resolve().parents[1] / "backup" / "backup_support.py")
support = importlib.util.module_from_spec(_SUPPORT)
_SUPPORT.loader.exec_module(support)
pg_new = support.pg_new  # the fixture that removes the restored databases

SEEDED = ("alembic_version", "currency")  # the migrations write these


def _as_old_books(engine, **at: str) -> None:
    """The books' rows in a schema made with each app of `at` at that older revision and every other branch the books
    hold at its head, each table by the older schema's own columns."""
    with engine.connect() as conn:
        held = br.classify(applied_revisions(conn)).plugins
    source = support.snapshot(engine)
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn)
        for name in REGISTRY.order:
            if name in held:
                upgrade(conn, at.get(name, f"{name}@head"))
        schema = MetaData()
        schema.reflect(conn)
        apps = [t for t in schema.sorted_tables if t.name not in CORE_TABLES and t.name != "alembic_version"]
        for t in apps:
            conn.exec_driver_sql(f'ALTER TABLE "{t.name}" DISABLE TRIGGER USER')
        for t in schema.sorted_tables:
            if t.name in SEEDED:
                continue
            key = [c.name for c in t.primary_key.columns]
            there = {tuple(row) for row in conn.execute(select(*t.primary_key.columns))}
            rows = [{c.name: r[c.name] for c in t.columns} for r in source[t.name]
                    if tuple(r[k] for k in key) not in there]
            if t.name == "stock_layer":  # a FIFO root layer names itself as its group
                rows.sort(key=lambda r: (r["group_id"] != r["id"], r["id"]))
            elif rows:
                rows = support.bk._restore_order(t, rows)
            for row in rows:
                conn.execute(t.insert().values(**row))
        for t in apps:
            conn.exec_driver_sql(f'ALTER TABLE "{t.name}" ENABLE TRIGGER USER')


def _completions(engine) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            "SELECT id, order_id, finished_line_no, good, value FROM mfg_work_order_completion")).mappings()]


@pytest.mark.postgres_only("created databases")
def test_an_old_backup_with_a_finished_work_order_is_upgraded_stock_before_manufacturing(engine, tmp_path, pg_new):
    shop = Shop(engine, "Part-A", "Part-B", "Widget")
    shop.received("Part-A", "100", "1.00")
    shop.received("Part-B", "100", "0.50")
    shop.bom("Widget", ("Part-A", "2"), ("Part-B", "3"))
    number = shop.released("Widget", "10")
    assert shop.play("complete_work_order", order=number, good="4")["data"]["value"] == "14.00"
    before = _completions(engine)
    _as_old_books(engine, stock="stock_0004", manufacturing="mfg_0007_planning_settings")
    br.backup(engine, tmp_path / "b")

    target = pg_new()
    result = ru.restore(tmp_path / "b", target)
    assert (result.recorded.plugins["stock"], result.recorded.plugins["manufacturing"]) == (
        "stock_0004", "mfg_0007_planning_settings")
    heads = {name: chain[0] for name, chain in br.chains()[1].items()}
    assert set(result.migrated.plugins) == set(result.recorded.plugins)
    assert result.migrated.plugins == {name: heads[name] for name in result.recorded.plugins}
    restored = support.open_target(target)
    try:
        check_installed(restored)
        assert _completions(restored) == before and D(before[0]["value"]) == D("14.00")
        with restored.connect() as conn:
            assert br.chains()[1]["manufacturing"][0] in applied_revisions(conn)
            assert conn.execute(text("SELECT lot_id, serial_id, lot, serial FROM mfg_work_order_completion"
                                     )).one() == (None, None, None, None)
    finally:
        restored.dispose()
