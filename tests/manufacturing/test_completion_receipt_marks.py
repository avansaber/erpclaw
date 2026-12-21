"""A work order's completion takes the lot and serial of its receipt from stock's own read."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.plugins import call_service
from erpclaw_manufacturing import tables as t

from work_order_books import MAIN, Shop


def _marks(shop, conn, entry_ids):
    ctx = company_ctx(conn, company_id=shop.company)
    return call_service(ctx, "manufacturing", "stock.entry_marks", {"entry_ids": entry_ids})["entries"]


def test_a_completion_keeps_the_receipts_lot_and_serial(engine):
    shop = Shop(engine, "Part")
    shop.stock_item("Widget", lot_tracked=True, serial_tracked=True)
    shop.stock_item("Frame")
    shop.received("Part", "2", "10.00")
    for item in ("Widget", "Frame"):
        shop.play("mfg_bom_save", finished_item=item, warehouse=MAIN, lines=[{"component": "Part", "qty": "1"}])
    tracked = shop.play("complete_work_order", order=shop.released("Widget", "1"), good="1", lot="Batch-1",
                        serial="Widget-1")
    plain = shop.play("complete_work_order", order=shop.released("Frame", "1"), good="1")
    assert (tracked["data"]["lot"], tracked["data"]["serial"]) == ("Batch-1", "Widget-1")
    assert "lot" not in plain["data"] and "serial" not in plain["data"]
    entry = metadata.tables["stock_ledger_entry"]
    completion = t.work_order_completion.c
    with engine.begin() as conn:
        for done, marks in ((tracked, ("Batch-1", "Widget-1")), (plain, (None, None))):
            row = conn.execute(select(completion.lot, completion.serial, completion.lot_id, completion.serial_id)
                               .where(completion.id == done["data"]["voucher_id"])).one()
            receipt = conn.execute(select(entry.c.id, entry.c.lot_id, entry.c.serial_id).where(
                entry.c.company_id == shop.company, entry.c.voucher_id == done["data"]["voucher_id"],
                entry.c.direction == "in")).one()
            assert tuple(row) == (*marks, receipt.lot_id, receipt.serial_id)
            assert _marks(shop, conn, [receipt.id]) == [{key: value for key, value in (
                ("entry", receipt.id), ("lot", marks[0]), ("serial", marks[1]), ("lot_id", receipt.lot_id),
                ("serial_id", receipt.serial_id)) if value is not None}]
        assert _marks(shop, conn, ["no such entry"]) == []
