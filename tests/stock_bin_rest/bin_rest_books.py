"""Books for the tests of the unassigned rest: the pick list tests' books (Main Warehouse, the default, holding 100
Widget at 12.00, and three customers), the bin rule tests' readers, and a reader of the refusal an approval met."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_pick_delivery"))
sys.path.insert(0, str(TESTS / "stock_bin_required"))

from pick_delivery_books import (amounts, approved, bin_stock, binned, card, confirm, deliver,  # noqa: E402,F401
                                 fresh, ledger_lines, order, pick, read, refused)
from rule_books import not_committed, places, put, receipt, supplier  # noqa: E402,F401


def stock_lines(b, voucher_type: str) -> int:
    """How many stock ledger entries of that voucher type the books hold."""
    from sqlalchemy import func, select

    from erpclaw_stock import tables as t

    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == b.company, t.entry.c.voucher_type == voucher_type)).scalar_one()

