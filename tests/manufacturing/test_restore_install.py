"""Restore old stock books, then install the newly available plugin."""
from datetime import date
import hashlib
import importlib.util
import json
from pathlib import Path
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool
import secrets

from conftest import PG_URL, drop_everything
from erpclaw_core import backup, backup_reflect, models as m, restore_upgrade
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY, check_books, install_plugin
from tests.support.demo_books import seed_demo
from erpclaw_stock import service as stock, tables as st
import pytest


# Computed by erpclaw_stock MANIFEST.digest() and
# erpclaw_core.manifest.artifact_digest() over plugins/erpclaw-stock/src/erpclaw_stock.
OLD_STOCK_VERSION = "0.1.3"
OLD_STOCK_MANIFEST = "f9dc98dfb31b3e1f08060e3d6a208e7b8c8f19d342c1f2eb8082ba627e51c32e"
OLD_STOCK_ARTIFACT = "1481fae6fb93f5ef5c7f726af322aea8b1f88fc2ebc2a1c9cb9c94007834a159"


@pytest.mark.postgres_only("created databases")
def test_restore_live_stock_then_install_manufacturing(engine, monkeypatch, tmp_path):
    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "manufacturing"])
    seed_demo(engine)
    monkeypatch.setattr(REGISTRY, "order", order)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item = new_id()
        conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name="Bearing", unit="unit", standard_rate="1"))
        wh = stock.create_warehouse(ctx, "Main")
        stock.make_stock_item(ctx, item, "fifo")
        trusted = stock.Trusted("restore installation fixture")
        stock.receive(ctx, new_id(), item, wh, "3.125", "12.3456", date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    support_path = Path(__file__).resolve().parents[1] / "backup" / "backup_support.py"
    spec = importlib.util.spec_from_file_location("manufacturing_backup_support", support_path)
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    support.upgradeable_books(engine, stock=backup_reflect.chains()[1]["stock"][0])
    tables = (*st.TABLES, m.posting, m.ledger_entry)
    def rows(conn):
        return {t.name: sorted(conn.execute(select(t)).all(), key=repr) for t in tables}
    with engine.connect() as conn:
        before = rows(conn)
        assert before["stock_ledger_entry"] and before["posting"] and before["ledger_entry"]
    backup_reflect.backup(engine, tmp_path / "backup")
    path = tmp_path / "backup"
    table_file = path / "tables" / "plugin_install.jsonl"
    records = [json.loads(line) for line in table_file.read_text().splitlines()]
    old = next(r for r in records if r["name"] == "stock")
    old.update(version=OLD_STOCK_VERSION, manifest_digest=OLD_STOCK_MANIFEST, artifact_digest=OLD_STOCK_ARTIFACT)
    lines = [json.dumps(r, separators=(",", ":"), sort_keys=True) for r in records]
    table_file.write_text("\n".join(lines) + "\n")
    manifest_file = path / "MANIFEST.json"
    manifest = json.loads(manifest_file.read_text())
    manifest["plugins"] = records
    manifest["tables"]["plugin_install"].update(rows=len(lines), sha256=hashlib.sha256("\n".join(lines).encode()).hexdigest())
    manifest_file.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    assert next(r for r in manifest["plugins"] if r["name"] == "stock")["version"] == OLD_STOCK_VERSION
    name = f"mfg_restore_{secrets.token_hex(6)}_test"
    target = backup.NewPostgresDatabase(PG_URL, name)
    restored = None
    try:
        restore_upgrade.restore(tmp_path / "backup", target)
        restored = make_engine(make_url(PG_URL).set(database=name).render_as_string(hide_password=False))
        with restored.connect() as conn:
            assert rows(conn) == before
            assert conn.execute(select(m.plugin_install.c.status).where(m.plugin_install.c.name == "manufacturing")).scalar_one() == "disabled"
            assert {n for n in inspect(conn).get_table_names() if n.startswith("mfg_")} == set(REGISTRY.plugins["manufacturing"].manifest.owned_tables)
        from erpclaw_core.plugins import enable_plugin
        with restored.begin() as conn:
            enable_plugin(conn, "manufacturing")
        with restored.connect() as conn:
            check_books(conn)
            assert rows(conn) == before
            assert {n for n in inspect(conn).get_table_names() if n.startswith("mfg_")} == set(REGISTRY.plugins["manufacturing"].manifest.owned_tables)
            installed = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "manufacturing")).mappings().one()
            assert installed["manifest_digest"] == REGISTRY.plugins["manufacturing"].manifest.digest()
            assert installed["artifact_digest"] == REGISTRY.plugins["manufacturing"].artifact_digest
    finally:
        if restored is not None:
            restored.dispose()
        admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            admin.dispose()
