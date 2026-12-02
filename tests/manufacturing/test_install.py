"""Installation on fresh books and books that already hold stock history."""
from datetime import date

from sqlalchemy import inspect, select, text

from conftest import drop_everything
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, install_plugin
from erpclaw_core.setup import create_company
from tests.support.demo_books import seed_demo
from erpclaw_stock import service as stock, tables as stock_tables


def record(conn):
    return conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "manufacturing")).mappings().one()


def test_fresh_install_creates_only_mfg_tables(engine, monkeypatch):
    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "manufacturing"])
    create_company(engine, "Fresh books")
    monkeypatch.setattr(REGISTRY, "order", order)
    plugin = REGISTRY.plugins["manufacturing"]
    tables = (*stock_tables.TABLES, m.posting, m.ledger_entry)
    with engine.connect() as conn:
        before_names = set(inspect(conn).get_table_names())
        before = {t.name: sorted(conn.execute(select(t)).all(), key=repr) for t in tables}
    install_plugin(engine, "manufacturing")
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert names - before_names == set(plugin.manifest.owned_tables)
        assert before_names <= names
        assert {t.name: sorted(conn.execute(select(t)).all(), key=repr) for t in tables} == before
        assert conn.execute(text("SELECT version_num FROM alembic_version WHERE version_num = 'mfg_0002_bom_warehouse'")).scalar_one()
        installed = record(conn)
        assert installed["manifest_digest"] == plugin.manifest.digest()
        assert installed["artifact_digest"] == plugin.artifact_digest
        assert plugin.manifest.contracts == {"mfg_bom_save": "write"} and [c.name for c in plugin.contracts] == ["mfg_bom_save"]


def test_upgrade_from_live_books_keeps_history(engine, monkeypatch):
    drop_everything(engine)
    order = REGISTRY.order
    monkeypatch.setattr(REGISTRY, "order", [n for n in order if n != "manufacturing"])
    seed_demo(engine)
    monkeypatch.setattr(REGISTRY, "order", order)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item = new_id()
        conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name="Bolt", unit="unit", standard_rate="1"))
        warehouse = stock.create_warehouse(ctx, "Main warehouse")
        stock.make_stock_item(ctx, item, "fifo")
        trusted = stock.Trusted("installation fixture")
        stock.receive(ctx, new_id(), item, warehouse, "3.125", "12.3456", date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    tables = (*stock_tables.TABLES, m.posting, m.ledger_entry)
    with engine.connect() as conn:
        before_names = set(inspect(conn).get_table_names())
        before = {t.name: sorted(conn.execute(select(t)).all(), key=repr) for t in tables}
        assert before["stock_ledger_entry"] and before["posting"] and before["ledger_entry"]
        assert not any(n.startswith("mfg_") for n in before_names)
    install_plugin(engine, "manufacturing")
    with engine.connect() as conn:
        assert set(inspect(conn).get_table_names()) - before_names == set(REGISTRY.plugins["manufacturing"].manifest.owned_tables)
        assert {t.name: sorted(conn.execute(select(t)).all(), key=repr) for t in tables} == before
        installed = record(conn)
        assert installed["manifest_digest"] == REGISTRY.plugins["manufacturing"].manifest.digest()
        assert installed["artifact_digest"] == REGISTRY.plugins["manufacturing"].artifact_digest
