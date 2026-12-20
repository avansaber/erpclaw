"""The open-lines read set covers every warehouse row that can change a line's warehouse,
including when no warehouse is chosen for the item at all."""
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, text

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.approvals import _row_digest
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import tables as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_undelivered"))
from undelivered_books import order, stocked  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manufacturing"))
from work_order_books import MAIN, SUPPLIER, Shop  # noqa: E402


def test_warehouse_rows_are_in_the_read_set_when_nothing_is_chosen(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    b.warehouse("East Warehouse", account=b.stock_account("1133", "Finished Goods"))
    order(b)
    with engine.begin() as conn:
        conn.execute(st.warehouse.update().values(is_default=False))
    with engine.connect() as conn:
        got = call_service(b.ctx(conn), "manufacturing", "sales.open_order_lines", {})
    assert [(r["warehouse_id"], r["warehouse"]) for r in got["lines"]] == [(None, None)]
    with engine.connect() as conn:
        every = set(conn.execute(select(st.warehouse.c.id)).scalars())
    assert {row for table, row in got["read_set"] if table == "stock_warehouse"} == every
    assert len(every) == 2


@pytest.mark.postgres_only("database triggers")
def test_the_stock_item_row_covers_the_warehouse_answer(engine, monkeypatch):
    """An item's own default warehouse lives on its stock item row: that row is in the read
    set, its digest (the compare an approval card makes) moves when the default changes,
    and the next read answers the new warehouse."""
    b = stocked(engine, monkeypatch)
    b.warehouse("East Warehouse", account=b.stock_account("1133", "Finished Goods"))
    order(b)
    with engine.connect() as conn:
        got = call_service(b.ctx(conn), "manufacturing", "sales.open_order_lines", {})
        row_id = conn.execute(select(st.stock_item.c.id).where(
            st.stock_item.c.item_id == b.ids["Copper Wire"])).scalar_one()
        before = _row_digest(conn, "stock_item", row_id)
    assert ("stock_item", row_id) in {(table, row) for table, row in got["read_set"]}
    assert [(r["warehouse_id"], r["warehouse"]) for r in got["lines"]] == \
        [(b.ids["Main Warehouse"], "Main Warehouse")]
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE stock_item DISABLE TRIGGER USER"))
        conn.execute(st.stock_item.update().where(st.stock_item.c.id == row_id).values(
            default_warehouse_id=b.ids["East Warehouse"]))
        conn.execute(text("ALTER TABLE stock_item ENABLE TRIGGER USER"))
    with engine.connect() as conn:
        after = _row_digest(conn, "stock_item", row_id)
        moved = call_service(b.ctx(conn), "manufacturing", "sales.open_order_lines", {})
    assert before != after
    assert [(r["warehouse_id"], r["warehouse"]) for r in moved["lines"]] == \
        [(b.ids["East Warehouse"], "East Warehouse")]


@pytest.mark.postgres_only("database triggers")
def test_changing_an_items_default_supersedes_the_demand_card(engine, monkeypatch):
    """The chain into a reorder card: the sold item's stock item row is bound in the card's
    read set, so moving its default warehouse after the preview supersedes the card."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    shop = Shop(engine, "Leaf-A", "Leaf-B", "Sub", "Widget")
    shop.bom("Sub", ("Leaf-A", "1"))
    shop.bom("Widget", ("Sub", "2"), ("Leaf-B", "3"))
    shop.play("create_sales_order", customer="Acme Corporation", delivery_date="2026-11-25",
              items=[{"item": "Widget", "quantity": "10"}])
    shop.play("set_reorder_level", item="Leaf-A", warehouse=MAIN, level="100", quantity="50",
              supplier=SUPPLIER)
    shop.play("add_warehouse", name="East Warehouse")
    card = approvals.propose(engine, REGISTRY.contracts["order_from_proposals"],
                             {"delivery_date": "2026-11-20"}, company_id=shop.company)
    assert card.status == "card", card.text
    with engine.connect() as conn:
        leaf_row = conn.execute(select(st.stock_item.c.id).where(
            st.stock_item.c.company_id == shop.company,
            st.stock_item.c.item_id == shop.ids["Widget"])).scalar_one()
        east_id = conn.execute(select(st.warehouse.c.id).where(
            st.warehouse.c.company_id == shop.company,
            st.warehouse.c.name == "East Warehouse")).scalar_one()
        stored = conn.execute(select(m.approval.c.read_set_json).where(
            m.approval.c.id == card.approval_id)).scalar_one()
    assert ["stock_item", leaf_row] in [row[:2] for row in json.loads(stored)]
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE stock_item DISABLE TRIGGER USER"))
        conn.execute(st.stock_item.update().where(st.stock_item.c.id == leaf_row).values(
            default_warehouse_id=east_id))
        conn.execute(text("ALTER TABLE stock_item ENABLE TRIGGER USER"))
    moved = approvals.approve(engine, card.approval_id, card.digest)
    assert moved.status == "superseded", moved
