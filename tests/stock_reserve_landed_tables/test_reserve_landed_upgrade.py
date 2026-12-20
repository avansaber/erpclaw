"""Books that hold stock upgrade through stock_0006.

Old entries keep their values byte for byte under the rebuilt checks; the new tables stay empty; the
guards stand afterwards.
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
from test_reserve_landed_migration import NEW

DAY = date(2026, 10, 20)
AT = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def refused(conn, statement, match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


CASE = {"name": "reserve landed upgrade", "books": {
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
def test_books_with_stock_upgrade_through_stock_0006(engine):
    books = sf.Books(engine, CASE)
    upgradeable_books(engine, core_head(), br.chains()[1]["sales"][0], "stock_0005")
    before = snapshot(engine)
    for table in ("stock_head", "stock_ledger_entry", "stock_layer", "stock_layer_take"):
        assert before[table], table
    assert {row["direction"] for row in before["stock_ledger_entry"]} == {"in", "out"}
    with engine.begin() as conn:
        upgrade(conn, "stock_0006")
    with engine.connect() as conn:
        assert "stock_0006" in applied_revisions(conn)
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
    # The guards stand: the old rows refuse change, the new tables refuse change and removal.
    with engine.begin() as conn:
        refused(conn, text("UPDATE stock_ledger_entry SET unit = 'box'"), "stock_ledger_entry: UPDATE refused")
        refused(conn, t.entry.insert().values(
            id=new_id(), company_id=books.company, item_id=books.sym("@item:wire"),
            warehouse_id=books.sym("@wh:main"), currency="USD", posting_date=DAY, seq=99,
            direction="out", qty="0", value=Decimal("0.00"), qty_after="9",
            value_after=Decimal("18.00"), voucher_type="sale", voucher_id="sale-9", line_no=1,
            created_at=AT), "ck_stock_ledger_entry_qty_positive")
        conn.execute(t.reservation.insert().values(
            id=new_id(), company_id=books.company, number="RSV-2026-00001",
            item_id=books.sym("@item:wire"), warehouse_id=books.sym("@wh:main"), qty="1",
            purpose="Job 12", operation_key=new_id(), created_by="owner", created_at=AT))
        refused(conn, text("UPDATE stock_reservation SET purpose = 'Job 13'"),
                "stock_reservation: UPDATE refused")
        refused(conn, text("DELETE FROM stock_reservation"), "stock_reservation: DELETE refused")


@pytest.mark.postgres_only("migration history")
def test_a_value_only_entry_passes_the_rebuilt_checks(engine):
    books = sf.Books(engine, CASE)
    upgradeable_books(engine, core_head(), br.chains()[1]["sales"][0], "stock_0005")
    with engine.begin() as conn:
        upgrade(conn, "stock@head")
    with engine.begin() as conn:
        receipt = conn.execute(text(
            "SELECT id FROM stock_ledger_entry WHERE company_id = :c AND direction = 'in' LIMIT 1"),
            {"c": books.company}).scalar_one()
        conn.execute(t.entry.insert().values(
            id=new_id(), company_id=books.company, item_id=books.sym("@item:wire"),
            warehouse_id=books.sym("@wh:main"), currency="USD", posting_date=DAY, seq=99,
            direction="adj", qty="0", value=Decimal("36.00"), qty_after="9",
            value_after=Decimal("54.00"), voucher_type="stock_landed_cost", voucher_id="lc-1",
            line_no=1, against_entry_id=receipt, created_at=AT))
        refused(conn, t.entry.insert().values(
            id=new_id(), company_id=books.company, item_id=books.sym("@item:wire"),
            warehouse_id=books.sym("@wh:main"), currency="USD", posting_date=DAY, seq=100,
            direction="out", qty="0", value=Decimal("0.00"), qty_after="9",
            value_after=Decimal("54.00"), voucher_type="sale", voucher_id="sale-9", line_no=1,
            created_at=AT), "ck_stock_ledger_entry_qty_positive")
