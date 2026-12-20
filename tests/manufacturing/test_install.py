"""Installation on fresh books and books that already hold stock history."""
from datetime import date

import pytest
from alembic import command
from sqlalchemy import inspect, select, text

from conftest import drop_everything
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.migrate import applied_revisions, config, upgrade_plugin
from erpclaw_core.plugins import REGISTRY, install_plugin
from erpclaw_core.setup import create_company
from tests.support.demo_books import seed_demo
from erpclaw_stock import service as stock, tables as stock_tables
from erpclaw_manufacturing import tables as mfg

from work_order_books import MAIN, Shop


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
        assert "mfg_0009_finished_tracking_ids" in applied_revisions(conn)
        installed = record(conn)
        assert installed["manifest_digest"] == plugin.manifest.digest()
        assert installed["artifact_digest"] == plugin.artifact_digest
        kits = {"mfg_bom_save": "write", "list_boms": "read", "get_bom": "read", "build_kit": "write",
                "unbuild_kit": "write", "create_work_order": "write", "release_work_order": "write",
                "complete_work_order": "write", "close_work_order": "write", "cancel_work_order": "write",
                "add_work_center": "write", "change_work_center": "write", "archive_work_center": "write",
                "list_work_centers": "read", "add_operation": "write", "list_operations": "read",
                "list_planned_work_orders": "read", "create_planned_work_orders": "write",
                "set_planning_settings": "write", "record_time_log": "write", "list_time_logs": "read"}
        assert plugin.manifest.contracts == kits and [c.name for c in plugin.contracts] == list(kits)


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


@pytest.mark.postgres_only("database triggers")
def test_upgrade_preserves_planned_modes_and_absorbed_cost(engine):
    """Upgrade a tracked partial completion and log against both frozen and pinned legacy operations."""
    shop = Shop(engine, "Part")
    shop.stock_item("Widget", lot_tracked=True, serial_tracked=True)
    shop.received("Part", "2", "10.00")
    shop.play("set_planning_settings", lead_days=7, horizon_days=30)
    shop.play("add_work_center", name="Mill", hour_rate="60.00", expense_account="6200")
    shop.play("add_work_center", name="Assembly", hour_rate="90.00", expense_account="6210")
    shop.play("mfg_bom_save", finished_item="Widget", warehouse=MAIN, lines=[{"component": "Part", "qty": "1"}],
              operations=[{"sequence": 1, "operation": "Cut", "work_center": "Mill", "minutes": "30"},
                          {"sequence": 1, "operation": "Polish", "work_center": "Assembly", "minutes": "10"}])
    number = shop.released("Widget", "2")
    pinned = shop.order("Widget", "2")
    shop.play("complete_work_order", order=number, good="1", lot="Batch-1", serial="Widget-1")
    with engine.begin() as conn:
        # Older completions had no tracking columns. Leave the original stock receipt intact.
        conn.execute(text("ALTER TABLE mfg_work_order_completion DISABLE TRIGGER mfg_work_order_completion_no_change"))
        conn.execute(mfg.work_order_completion.update().values(lot=None, serial=None))
        conn.execute(text("ALTER TABLE mfg_work_order_completion ENABLE TRIGGER mfg_work_order_completion_no_change"))
        with pytest.raises(RuntimeError, match="planning settings are saved"), conn.begin_nested():
            command.downgrade(config(conn), "mfg_0006_work_order_operations")
        assert inspect(conn).has_table("mfg_time_log")
        command.downgrade(config(conn), "mfg_0007_planning_settings")
        settings = mfg.planning_settings.c
        assert conn.execute(select(settings.lead_days, settings.horizon_days)).one() == (7, 30)
        # The old bill could use the same name and sequence at different centers.
        for table, trigger in [("mfg_bom_operation_line", "no_change"), ("mfg_work_order_operation", "fixed")]:
            conn.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {table}_{trigger}"))
            conn.execute(text(f"UPDATE {table} SET operation = 'Cut' WHERE operation = 'Polish'"))
            conn.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {table}_{trigger}"))
        upgrade_plugin(conn, "manufacturing")
        assert conn.execute(select(mfg.bom_operation_line.c.mode)).scalars().all() == ["planned", "planned"]
        x = mfg.work_order_operation
        assert conn.execute(select(x.c.mode, x.c.absorbed, x.c.absorbed_units).order_by(x.c.line_no)).all() == [
            ("planned", "30.00", "0"), ("planned", "15.00", "0")]
        completion = mfg.work_order_completion.c
        assert conn.execute(select(completion.lot, completion.serial)).one() == ("Batch-1", "Widget-1")
        assert conn.execute(select(settings.lead_days, settings.horizon_days)).one() == (7, 30)
    assert shop.read("get_bom", item="Widget")["data"]["operation_modes"] == ["planned", "planned"]
    assert any("Batch-1" in ref and "Widget-1" in ref for ref in shop.traveler(number).references)
    assert shop.play("complete_work_order", order=number, good="1", lot="Batch-1",
                     serial="Widget-2")["data"]["value"] == "55.00"
    cuts = [{"sequence": 1, "operation": "Cut", "work_center": center, "minutes": minutes}
            for center, minutes in [("Mill", "30"), ("Assembly", "10")]]
    revision = dict(finished_item="Widget", warehouse=MAIN, lines=[{"component": "Part", "qty": "2"}])
    edit = shop.card("mfg_bom_save", **revision, operations=cuts)
    assert [value for label, value in shop.rows(edit) if label == "Change"] == ["Part: 1 to 2"]
    shop.approve(edit)
    saved = shop.read("get_bom", item="Widget")["data"]
    assert [step["work_center"] for step in saved["operations"]] == ["Mill", "Assembly"]
    assert saved["operation_modes"] == ["planned", "planned"]

    keep_second = shop.card("mfg_bom_save", **revision, operations=[cuts[1] | {"mode": "actual"}])
    assert [value for label, value in shop.rows(keep_second) if label == "Change"] == [
        "Removed 1. Cut on Mill (line 1)", "1. Cut on Assembly (line 2) costing: planned to actual"]
    edit = shop.card("mfg_bom_save", **revision, operations=[cuts[0] | {"mode": "actual"}])
    assert [value for label, value in shop.rows(edit) if label == "Change"] == [
        "1. Cut on Mill (line 1) costing: planned to actual", "Removed 1. Cut on Assembly (line 2)"]
    shop.approve(edit)
    assert shop.read("get_bom", item="Widget")["data"]["operation_modes"] == ["actual"]
    shop.play("change_work_center", work_center="Assembly", hour_rate="60.00")
    shop.play("release_work_order", order=pinned)
    for order in (number, pinned):
        fields = dict(order=order, minutes="60", good="1")
        choices = None
        for selector in (1, "1", "Cut"):
            refused = shop.refused("record_time_log", operation=selector, **fields)
            assert refused["code"] == "mfg_operation_ambiguous"
            if choices is None:
                choices = refused["choices"]
            assert refused["choices"] == choices
        assert [choice["label"] for choice in choices] == [
            "1. Cut on Mill (line 1)", "1. Cut on Assembly (line 2)"]
        costs = ["60.00", "90.00" if order == number else "60.00"]
        for line, (choice, center, cost) in enumerate(zip(choices, ["Mill", "Assembly"], costs, strict=True), 1):
            card = shop.card("record_time_log", **fields, **choice["fields"])
            posted = shop.approve(card)
            repeat = shop.approve(card)
            assert posted["kind"] == "posted" and repeat["data"] == posted["data"]
            for result in (posted, repeat):
                assert choice["label"] in result["text"]
                assert (result["data"]["line_no"], result["data"]["work_center"], result["data"]["cost"]) == (
                    line, center, cost)
        listed = shop.read("list_time_logs", order=order)
        for key in ("logs", "totals"):
            assert [(r["line_no"], r["work_center"], r["cost"]) for r in listed["data"][key]] == [
                (1, "Mill", costs[0]), (2, "Assembly", costs[1])]
        for choice in choices:
            assert listed["text"].count(choice["label"]) == 2
    with pytest.raises(RuntimeError, match="downgrade would lose"):
        with engine.begin() as conn:
            command.downgrade(config(conn), "mfg_0007_planning_settings")
