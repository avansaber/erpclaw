"""Review, approve and replay manufacturing planning cards."""
from alembic import command
import pytest
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.db import metadata
from erpclaw_core.migrate import config
from erpclaw_core.plugins import REGISTRY
from erpclaw_manufacturing import tables as t
from erpclaw_stock import service as stock

from test_planning_demand import demand, quantities, sale, shop
from work_order_books import MAIN


def count(shop, table, *filters):
    with shop.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table).where(
            table.c.company_id == shop.company, *filters)).scalar_one()


def replay(shop, action, card, expected):
    with shop.engine.connect() as conn:
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        result = REGISTRY.contracts[action].find_by_operation_key(shop.ctx(conn), key)
    assert result.data == expected["data"]
    assert shop.approve(card)["data"] == expected["data"]


def test_make_planned_orders_once(shop):
    """Case 8. A card makes the listed work once, and drafts still need the same leaves."""
    with shop.engine.begin() as conn:
        ctx = shop.ctx(conn)
        stock.create_warehouse(ctx, "East Warehouse", account_id=stock.warehouse(ctx, shop.ids[MAIN])["account_id"])
    bill = shop.play("mfg_bom_save", finished_item="Widget", warehouse="East Warehouse",
                     lines=[{"component": "Sub", "qty": "2"}, {"component": "Leaf-B", "qty": "3"}])
    sale(shop)
    result = shop.read("list_planned_work_orders")["data"]
    assert quantities(result, "planned") == {"Sub": "20", "Widget": "10"}
    assert (result["lead_days"], result["horizon_days"]) == (0, 90)
    assert {(r["item"], r["rev_no"], r["needed_date"]) for r in result["planned"]} == {
        ("Sub", 1, "2026-11-25"), ("Widget", 2, "2026-11-25"),
    }

    action = "create_planned_work_orders"
    before = shop.entries()
    card = shop.card(action)
    shown = dict(shop.rows(card))
    assert shown["Sub"] == "20 at Main Warehouse, bill revision 1, needed 2026-11-25"
    assert shown["Widget"] == "10 at Main Warehouse, bill revision 2, needed 2026-11-25"
    assert shop.needs(card).get("amount") is None
    posted = shop.approve(card)
    assert posted["kind"] == "posted", posted
    replay(shop, action, card, posted)
    assert count(shop, t.work_order) == 2
    orders = [shop.order_row(n) for n in posted["data"]["numbers"]]
    assert {(r["finished_item_id"], r["qty"]) for r in orders} == {(shop.ids["Widget"], "10"), (shop.ids["Sub"], "20")}
    assert all(r["warehouse_id"] == shop.ids[MAIN] and r["status"] == "draft" and r["rev_id"] for r in orders)
    assert next(r["rev_id"] for r in orders if r["finished_item_id"] == shop.ids["Widget"]) == bill["data"]["revision_id"]
    assert shop.entries() == before
    assert quantities(demand(shop)) == {"Leaf-A": "20", "Leaf-B": "30"}
    assert shop.read("list_planned_work_orders")["data"]["planned"] == []
    refused = shop.refused(action)
    assert refused["code"] == "mfg_nothing_planned"
    assert refused["text"] == ("Nothing is planned: stock on hand, open orders and released work already cover "
                               "every open sales line in the horizon.")


@pytest.mark.postgres_only("migration history")
def test_settings_defaults_and_card(shop):
    """Case 9. Default, change, replay and refuse bad days without saving them."""
    def settings():
        result = shop.read("list_planned_work_orders")["data"]
        return result["lead_days"], result["horizon_days"]

    assert settings() == (0, 90)
    action = "set_planning_settings"
    assert count(shop, m.audit_log, m.audit_log.c.action == action) == 0
    entries = shop.entries()
    card = shop.card(action, lead_days=7, horizon_days=30)
    shown = dict(shop.rows(card))
    assert shown["Lead days"] == "0 now, 7 proposed"
    assert shown["Horizon days"] == "90 now, 30 proposed"
    assert shop.needs(card).get("amount") is None
    posted = shop.approve(card)
    assert posted["kind"] == "posted", posted
    assert settings() == (7, 30)
    written = count(shop, m.audit_log)
    replay(shop, action, card, posted)
    assert count(shop, m.audit_log) == written
    assert count(shop, m.audit_log, m.audit_log.c.action == action) == 1
    for lead, horizon, words in [(-1, 30, "Lead days must be zero or more."),
                                (7, 0, "Horizon days must be at least one day.")]:
        refused = shop.refused(action, lead_days=lead, horizon_days=horizon)
        assert (refused["code"], refused["text"]) == ("bad_days", words)
    assert settings() == (7, 30)
    shop.play(action, lead_days=5, horizon_days=45)
    replay(shop, action, card, posted)
    assert settings() == (5, 45)
    assert count(shop, m.audit_log, m.audit_log.c.action == action) == 2
    assert shop.entries() == entries
    with shop.engine.begin() as conn:
        command.downgrade(config(conn), "mfg_0007_planning_settings")
        saved = t.planning_settings.c
        assert conn.execute(select(saved.lead_days, saved.horizon_days).where(
            saved.company_id == shop.company)).one() == (5, 45)
        with pytest.raises(RuntimeError, match="planning settings are saved"):
            command.downgrade(config(conn), "mfg_0006_work_order_operations")
        conn.rollback()
    assert settings() == (5, 45)


def test_sales_line_with_no_warehouse_is_skipped(shop):
    """Case 10. With two warehouses and neither default there is one skipped made line."""
    warehouse = metadata.tables["stock_warehouse"]
    shop.bom("Motor Housing Unit", ("Leaf-A", "1"))
    with shop.engine.begin() as conn:
        stock.create_warehouse(shop.ctx(conn), "East Warehouse", account_id=stock.warehouse(
            shop.ctx(conn), shop.ids[MAIN])["account_id"])
        conn.execute(warehouse.update().where(warehouse.c.company_id == shop.company).values(is_default=False))
    sale(shop, item="Motor Housing Unit")
    result = shop.read("list_planned_work_orders")["data"]
    assert result["planned"] == []
    assert result["skipped_no_warehouse"] == 1
