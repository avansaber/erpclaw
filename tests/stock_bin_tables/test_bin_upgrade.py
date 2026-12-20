"""Books that hold stock and barcodes upgrade through stock_0007.

Old entries, vouchers, lines and barcodes keep their values byte for byte; the new columns stay
empty and the new tables stay empty; the guards stand afterwards.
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
from erpclaw_stock import barcodes, tables as t
from test_bin_migration import NEW

DAY = date(2026, 10, 20)
AT = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def refused(conn, statement, match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


CASE = {"name": "bin upgrade", "books": {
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
]}


def _seeded(books):
    """An item barcode and a count voucher with one line, as the older books hold them."""
    with books.engine.begin() as conn:
        conn.execute(t.barcode.insert().values(
            id=new_id(), company_id=books.company, code="WIDGET-1", kind="plain",
            item_id=books.sym("@item:wire"), created_at=AT))
        voucher = {"id": new_id(), "company_id": books.company, "kind": "count", "number": "V-1",
                   "posting_date": DAY, "created_at": AT}
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher_line.insert().values(
            id=new_id(), company_id=books.company, voucher_id=voucher["id"], line_no=1,
            item_id=books.sym("@item:wire"), warehouse_id=books.sym("@wh:main"), currency="USD",
            qty_moved="1", direction="in", value=Decimal("2.00")))


@pytest.mark.postgres_only("migration history")
def test_books_with_stock_and_barcodes_upgrade_through_stock_0007(engine):
    books = sf.Books(engine, CASE)
    _seeded(books)
    upgradeable_books(engine, core_head(), br.chains()[1]["sales"][0], "stock_0006")
    before = snapshot(engine)
    assert before["stock_ledger_entry"] and before["stock_barcode"], "the older books hold rows"
    assert before["stock_voucher"] and before["stock_voucher_line"]
    assert all(row["item_id"] is not None for row in before["stock_barcode"])
    with engine.begin() as conn:
        upgrade(conn, "stock_0007")
    with engine.connect() as conn:
        assert "stock_0007" in applied_revisions(conn)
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
    for row in after["stock_voucher_line"]:
        assert row["bin_id"] is None
    for row in after["stock_barcode"]:
        assert (row["item_id"], row["bin_id"]) != (None, None)
        assert row["bin_id"] is None
    # An item row still resolves after the upgrade.
    with engine.connect() as conn:
        found = barcodes.resolve_barcode(books.ctx(conn), "WIDGET-1")
        assert found["item"]["id"] == books.sym("@item:wire") and found["unit"] is None
    # The guards stand: the bins refuse removal and foreign changes, and take their own.
    with engine.begin() as conn:
        made = {"id": new_id(), "company_id": books.company, "warehouse_id": books.sym("@wh:main"),
                "code": "A-01", "kind": "bin", "active": True, "created_at": AT}
        conn.execute(t.bin.insert().values(**made))
        row = {"id": new_id(), "company_id": books.company, "bin_id": made["id"],
               "item_id": books.sym("@item:wire"), "qty": "4"}
        conn.execute(t.bin_stock.insert().values(**row))
        conn.execute(t.bin.update().where(t.bin.c.id == made["id"]).values(code="A-02"))
        conn.execute(t.bin_stock.update().where(t.bin_stock.c.id == row["id"]).values(qty="3"))
        refused(conn, text("UPDATE stock_bin SET kind = 'rack'"), "stock_bin: UPDATE refused")
        refused(conn, text("DELETE FROM stock_bin"), "stock_bin: DELETE refused")
        refused(conn, text("DELETE FROM stock_bin_stock"), "stock_bin_stock: DELETE refused")
        refused(conn, t.barcode.insert().values(
            id=new_id(), company_id=books.company, code="NOWHERE", kind="plain",
            item_id=None, bin_id=None, created_at=AT), "ck_stock_barcode_target")
