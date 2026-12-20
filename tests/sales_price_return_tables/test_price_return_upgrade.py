"""A backup from the earlier sales revision restores and upgrades with the new tables empty."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backup"))
from backup_support import open_target, pg_new, snapshot, upgradeable_books  # noqa: E402,F401 (fixtures)

from sqlalchemy import select, text

from erpclaw_core import backup_reflect as br
from erpclaw_core.migrate import core_head
from erpclaw_sales import tables as sales_t

from price_return_books import Books


@pytest.mark.postgres_only("migration history")
def test_a_backup_from_sales_0016_upgrades_with_new_tables_empty(engine, tmp_path, pg_new):
    b = Books(engine, "Upgrade Price Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 3}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    number = so.data["number"]
    upgradeable_books(engine, core_head(), "sales_0016")
    with engine.connect() as conn:
        assert conn.execute(select(sales_t.order.c.number).where(
            sales_t.order.c.company_id == b.company)).scalar_one() == number
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    from erpclaw_core import restore_upgrade as ru

    result = ru.restore(tmp_path / "b", target)
    assert result.migrated.plugins["sales"] == br.chains()[1]["sales"][0]
    restored = open_target(target)
    try:
        after = snapshot(restored)
        assert len(after["sales_order"]) == 1
        for table in ("sales_price_list", "sales_item_price", "sales_customer_price", "sales_return",
                      "sales_return_line"):
            assert after[table] == [], table
        with restored.connect() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM sales_order WHERE number = :n"), {"n": number}).scalar_one() == 1
    finally:
        restored.dispose()
