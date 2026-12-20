"""Installing a plugin the books hold switched off names the switch-on.

A restore records a loaded plugin the books never had as switched
off (its plugin_install row with status disabled, its tables at head). Asked
to install it then, _install_checks must not say "already installed" with
nothing to do: it names the switch-on in the door's own words, and offers
switch_on_plugin. An installed and switched-on plugin keeps today's refusal.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import inspect, select

from backup_support import pg_new, open_target, upgradeable_books  # noqa: F401
from conftest import drop_everything
from erpclaw_core import backup_reflect, models as m, restore_upgrade
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, install_plugin
from tests.support.demo_books import seed_demo
from erpclaw_stock import service as stock

# Computed by erpclaw_stock MANIFEST.digest() and
# erpclaw_core.manifest.artifact_digest() over plugins/erpclaw-stock/src/erpclaw_stock.
OLD_STOCK_VERSION = "0.1.3"
OLD_STOCK_MANIFEST = "f9dc98dfb31b3e1f08060e3d6a208e7b8c8f19d342c1f2eb8082ba627e51c32e"
OLD_STOCK_ARTIFACT = "1481fae6fb93f5ef5c7f726af322aea8b1f88fc2ebc2a1c9cb9c94007834a159"


@pytest.mark.postgres_only("migration history")
def test_restore_then_install_names_the_switch_on(engine, monkeypatch, tmp_path, pg_new):
    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "manufacturing"])
    seed_demo(engine)
    monkeypatch.setattr(REGISTRY, "order", order)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item = new_id()
        conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name="Bearing", unit="unit",
                                            standard_rate="1"))
        wh = stock.create_warehouse(ctx, "Main")
        stock.make_stock_item(ctx, item, "fifo")
        trusted = stock.Trusted("restore installation fixture")
        stock.receive(ctx, new_id(), item, wh, "3.125", "12.3456", date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    upgradeable_books(engine, stock=backup_reflect.chains()[1]["stock"][0])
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
    manifest["tables"]["plugin_install"].update(rows=len(lines),
                                                sha256=hashlib.sha256("\n".join(lines).encode()).hexdigest())
    manifest_file.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    assert next(r for r in manifest["plugins"] if r["name"] == "stock")["version"] == OLD_STOCK_VERSION
    target = pg_new()
    restore_upgrade.restore(tmp_path / "backup", target)
    restored = open_target(target)
    try:
        with restored.connect() as conn:
            assert conn.execute(select(m.plugin_install.c.status).where(
                m.plugin_install.c.name == "manufacturing")).scalar_one() == "disabled"
            assert {n for n in inspect(conn).get_table_names() if n.startswith("mfg_")} == set(
                REGISTRY.plugins["manufacturing"].manifest.owned_tables)
        with pytest.raises(Refusal) as caught:
            install_plugin(restored, "manufacturing")
        assert caught.value.code == "plugin_installed"
        assert caught.value.message == "Manufacturing is not switched on in these books. A card can switch it on."
        assert caught.value.data.get("next_action") == "switch_on_plugin"
        assert caught.value.data.get("next_fields") == {"plugin": "manufacturing"}
    finally:
        restored.dispose()


def test_install_enabled_plugin_keeps_already_installed(engine):
    with pytest.raises(Refusal) as caught:
        install_plugin(engine, "manufacturing")
    assert caught.value.code == "plugin_installed"
    assert caught.value.message == "The manufacturing app is already installed in these books."
    assert "next_action" not in caught.value.data
