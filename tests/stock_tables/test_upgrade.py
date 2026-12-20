"""Books that hold stock upgrade through stock_0005.

Old entries, layers, vouchers and lines keep their values byte for byte; the new columns stay empty and the new
tables stay empty; the guards stand afterwards.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))
sys.path.insert(0, str(TESTS / "backup"))

import stock_fixtures as sf
from backup_support import snapshot, upgradeable_books
from erpclaw_core import backup_reflect as br
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_stock import tables as t
from test_migration import NEW

DAY = date(2026, 10, 20)


def refused(conn, statement, match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)

CASE = {"name": "stock upgrade", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
    "items": {"@item:wire": {"method": "moving_average"}, "@item:bolt": {"method": "fifo"}},
    "default_warehouse": "@wh:main",
}, "before": [
    {"op": "receive", "voucher": "@v:receipt", "item": "@item:wire", "warehouse": "@wh:main",
     "qty": "10", "rate": "2.00", "date": DAY.isoformat()},
    {"op": "issue", "voucher": "@v:sale", "item": "@item:wire", "warehouse": "@wh:main", "qty": "1",
     "as": "s1", "date": DAY.isoformat()},
    {"op": "receive", "voucher": "@v:receipt2", "item": "@item:bolt", "warehouse": "@wh:main",
     "qty": "4", "rate": "3.00", "date": DAY.isoformat()},
    {"op": "issue", "voucher": "@v:sale2", "item": "@item:bolt", "warehouse": "@wh:main", "qty": "2",
     "as": "s2", "date": DAY.isoformat()},
]}


@pytest.mark.postgres_only("migration history")
def test_books_with_stock_upgrade_through_stock_0005(engine):
    books = sf.Books(engine, CASE)
    with engine.begin() as conn:
        voucher = {"id": new_id(), "company_id": books.company, "kind": "count", "number": "V-1",
                   "posting_date": DAY, "created_at": datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)}
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher_line.insert().values(
            id=new_id(), company_id=books.company, voucher_id=voucher["id"], line_no=1,
            item_id=books.sym("@item:wire"), warehouse_id=books.sym("@wh:main"), currency="USD",
            qty_moved="1", direction="in", value=Decimal("2.00")))
    upgradeable_books(engine, core_head(), br.chains()[1]["sales"][0], "stock_0004")
    before = snapshot(engine)
    for table in ("stock_head", "stock_ledger_entry", "stock_layer", "stock_layer_take", "stock_voucher",
                  "stock_voucher_line"):
        assert before[table], table
    with engine.begin() as conn:
        upgrade(conn, "stock_0005")
    with engine.connect() as conn:
        assert "stock_0005" in applied_revisions(conn)
    with engine.begin() as conn:
        upgrade(conn, "stock@head")
    with engine.connect() as conn:
        assert "stock_0011" in applied_revisions(conn)
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, rate and quantity, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    for name in NEW:
        assert after[name] == [], name
    for row in after["stock_ledger_entry"]:
        assert (row["lot_id"], row["serial_id"], row["unit"], row["unit_qty"]) == (None, None, None, None)
    for row in after["stock_layer"]:
        assert row["lot_id"] is None
    for row in after["stock_voucher"]:
        assert row["count_plan_id"] is None
    for row in after["stock_voucher_line"]:
        assert (row["lot_id"], row["unit"], row["unit_qty"]) == (None, None, None)
    # The guards stand: the old rows refuse change, the warehouse keeps its new rule.
    with engine.begin() as conn:
        refused(conn, text("UPDATE stock_ledger_entry SET unit = 'box'"), "stock_ledger_entry: UPDATE refused")
        conn.execute(text("UPDATE stock_warehouse SET name = name || 'x' WHERE company_id = :c"),
                     {"c": books.company})
        refused(conn, text("UPDATE stock_warehouse SET position = position WHERE company_id = :c").bindparams(
            c=books.company), "stock_warehouse: UPDATE refused")
