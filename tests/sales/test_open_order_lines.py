"""The open-lines read uses live deliveries and the defaults in the warehouse read."""
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales import tables as t
from erpclaw_stock import tables as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_undelivered"))
from undelivered_books import cancel, deliver, order, stocked


@pytest.mark.parametrize("stock_on", [True, False], ids=["stock_on", "stock_off"])
def test_all_open_lines_with_due_quantities(engine, monkeypatch, stock_on):
    """Cases 16 and 22. Keep all due lines, even when the warehouse read is unavailable."""
    b = stocked(engine, monkeypatch)
    b.item("Widget", "20", default_warehouse=b.ids["Main Warehouse"])
    submitted = order(b, items=[{"item": "Widget", "quantity": "10"}, {"item": "Copper Wire", "quantity": "2"}])
    partial = order(b, qty="6", delivery="2026-11-19")
    deliver(b, partial, 3)
    delivered = order(b)
    deliver(b, delivered)
    cancel(b, order(b))
    with engine.begin() as conn:
        conn.execute(st.warehouse.update().where(st.warehouse.c.id == b.ids["Main Warehouse"]).values(is_default=False))
    b.warehouse("East Warehouse", account=b.stock_account("1133", "Finished Goods"), default=True)
    if not stock_on:
        with engine.begin() as conn:
            conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "stock").values(status="disabled"))
    with engine.connect() as conn:
        got = call_service(b.ctx(conn), "manufacturing", "sales.open_order_lines", {})
        service = REGISTRY.services["sales.open_order_lines"]
        assert service.effect == "read"
        assert {(table, row) for table, row in got["read_set"] if table == "sales_delivery_line"} == {
            ("sales_delivery_line", row) for row in conn.execute(select(
                t.delivery_line.c.id)).scalars()}
    assert [(r["number"], r["line"], r["item"], r["due"], r["delivery_date"]) for r in got["lines"]] == [
        (partial, 1, "Copper Wire", "3", "2026-11-19"),
        (submitted, 1, "Widget", "10", "2026-11-20"),
        (submitted, 2, "Copper Wire", "2", "2026-11-20")]
    destinations = ["East Warehouse", "Main Warehouse", "East Warehouse"]
    assert [(r["warehouse_id"], r["warehouse"]) for r in got["lines"]] == [
        (b.ids[warehouse], warehouse) if stock_on else (None, None) for warehouse in destinations]
