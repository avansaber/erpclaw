"""Books with a freight from before the update take stock_0012, then the freight is undone after its goods left.

The undo writes `cut` entries, which only the rebuilt entry checks admit, and a row of what it took back from the
sale. Afterwards the stock books agree, and a backup restores into equal books. On PostgreSQL the books are first
put back to their shape before stock_0012 (the table gone, the three entry checks of stock_0006), and the update
runs on them with their freight and their sale in; the file books build their tables from the definitions.
"""
from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select

from conftest import IS_SQLITE_RUN
from erpclaw_core import backup as bk
from erpclaw_core.db import make_engine
from erpclaw_core.migrate import applied_revisions, upgrade
from erpclaw_stock import tables as t

from landed_cost_books import check_ok, company, head_of, play, receive_gr, record_bill, sell, setup_books
from landed_cost_reversal_books import balance

VERSIONS = Path(t.__file__).parent / "migrations" / "versions"
CHECKS = ("ck_stock_entry_direction", "ck_stock_ledger_entry_qty_positive", "ck_stock_entry_adj")


def _revision(name: str):
    spec = importlib.util.spec_from_file_location(f"full_undo_update_{name}", VERSIONS / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _before_the_update(engine) -> None:
    """The books as they were at stock_0011: no table of what an undo took back, the entry checks of stock_0006."""
    old = {}
    for statement in _revision("stock_0006_reservations_landed_cost.py").ALTERS:
        if "ADD CONSTRAINT" in statement:
            old[statement.split("ADD CONSTRAINT ")[1].split(" ")[0]] = statement
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE stock_landed_cost_undone")
        for name in CHECKS:
            conn.exec_driver_sql(f"ALTER TABLE stock_ledger_entry DROP CONSTRAINT {name}")
            conn.exec_driver_sql(old[name])
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = 'stock_0011' WHERE version_num = 'stock_0012'")
    with engine.connect() as conn:
        assert "stock_0012" not in applied_revisions(conn)


def _restored(engine, folder: Path):
    """A backup of the books restored into new books of the same edition."""
    bk.backup(engine, folder / "b")
    if IS_SQLITE_RUN:
        bk.restore(folder / "b", bk.NewSqliteFile(folder / "restored.db"))
        return make_engine("sqlite:///" + str(folder / "restored.db")), lambda: None
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import test_backup

    return test_backup._restored(folder / "b"), test_backup._drop_made


def test_books_with_a_freight_take_the_update_and_its_undo_restores(engine, tmp_path):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    play(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": "BILL-2026-00001"})
    invoice = sell(engine, cid, "Widget", "4", "5.00")[1].data["number"]
    if not IS_SQLITE_RUN:
        _before_the_update(engine)
        with engine.begin() as conn:
            upgrade(conn, "stock@head")
        with engine.connect() as conn:
            assert "stock_0012" in applied_revisions(conn)
    check_ok(engine, cid)

    out = play(engine, cid, {"landed_cost": "LC-2026-00001"}, "reverse_landed_cost")[1]

    assert out.text == ("Reversed LC-2026-00001: back to freight 10.00 USD: 6.00 from Main Warehouse, 4.00 from "
                        "cost of goods.")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "12.00")
    assert balance(engine, cid, "6010") == "10.00"
    check_ok(engine, cid)
    with engine.connect() as conn:
        assert conn.execute(select(t.entry.c.direction, t.entry.c.value).where(
            t.entry.c.company_id == cid, t.entry.c.direction == "cut")).all() == [("cut", Decimal("6.00"))]
        assert conn.execute(select(func.count()).select_from(t.landed_cost_undone)).scalar_one() == 1
    restored, drop = _restored(engine, tmp_path)
    try:
        assert bk.book_diff(engine, restored) == []
        with restored.connect() as conn:
            assert conn.execute(select(t.landed_cost_undone.c.qty, t.landed_cost_undone.c.value)).all() == [
                (Decimal("4"), Decimal("4.00"))]
    finally:
        restored.dispose()
        drop()
    assert invoice
