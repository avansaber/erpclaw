"""Books for the scan and label tests: the packing tests' books (Main Warehouse, the default, holding 100 Widget at
12.00, and three customers), Gizmo beside Widget, codes stuck on items by card, and a bin's code as stock keeps it."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_packing"))

from packing_books import (DAY, amounts, approved, binned, card, confirm, fresh, lines, order,  # noqa: E402,F401
                           pack, packages, pick, pick_row, picked, read, receive_goods, refused, slip, tracked_item)
from pick_books import SUPPLIER  # noqa: E402,F401
from sales_books import Books  # noqa: E402
from sqlalchemy import select  # noqa: E402

from erpclaw_core.common import new_id  # noqa: E402
from erpclaw_core.db import metadata  # noqa: E402


def with_gizmo(b: Books) -> Books:
    """Gizmo kept in stock beside Widget: 50 on hand in Main Warehouse at 40.00."""
    b.item("Gizmo", "40.00")
    b.receive("Gizmo", "Main Warehouse", "50", "40.00", DAY)
    return b


def coded(b: Books, code: str, item: str, **fields):
    """A barcode stuck on the item by card; the card and the outcome."""
    return approved(b, "add_barcode", code=code, item=item, **fields)


def bin_code(b: Books, code: str, bin_code_: str = "A-01") -> None:
    """A bin's barcode as stock keeps it: one barcode row that names the bin of Main Warehouse, and no item."""
    bins, codes = metadata.tables["stock_bin"], metadata.tables["stock_barcode"]
    with b.engine.begin() as conn:
        bin_id = conn.execute(select(bins.c.id).where(bins.c.company_id == b.company,
                                                      bins.c.code == bin_code_)).scalar_one()
        conn.execute(codes.insert().values(id=new_id(), company_id=b.company, code=code, kind="plain", item_id=None,
                                           bin_id=bin_id, created_at=datetime.now(timezone.utc)))


def supplier(b: Books) -> None:
    """The supplier the goods receipts come from, once."""
    if SUPPLIER not in b.ids:
        approved(b, "add_supplier", name=SUPPLIER)
        b.ids[SUPPLIER] = SUPPLIER


def received(b: Books, item: str, qty: str, rate: str = "12.00", **line) -> str:
    """Goods received by card into Main Warehouse, not billed yet; the receipt's number."""
    supplier(b)
    _, out = approved(b, "record_goods_received", supplier=SUPPLIER, settlement="still_owed",
                      warehouse="Main Warehouse", lines=[{"item": item, "quantity": qty, "rate": rate, **line}])
    return out.data["number"]


def labels(b: Books, **fields) -> list[tuple[str, str, str]]:
    """The label rows the read gives, as (what, of, value)."""
    return amounts(read(b, "get_labels", **fields))
