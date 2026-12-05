"""Books for the confirm and picked-delivery tests: the pick list tests' books (Main Warehouse, the default, holding
100 Widget at 12.00, and three customers), with readers for a pick list's row, a delivery and its posting."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_picks"))

from pick_books import (DAY, SUPPLIER, amounts, approved, card, figures, fresh, ledger_lines, lines,  # noqa: E402,F401
                        order, pick, read, receive_goods, refused, tracked_item)
from sales_books import Books  # noqa: E402
from sqlalchemy import select  # noqa: E402

from erpclaw_core.db import metadata  # noqa: E402
from erpclaw_sales import tables as st  # noqa: E402


def binned(engine, name: str = "Picked Co") -> Books:
    """The pick books with bin A-01 holding all 100 widgets."""
    b = fresh(engine, name)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="100", to_bin="A-01")
    return b


def confirm(b: Books, number: str, **fields):
    """The pick list confirmed by card; the card and the outcome."""
    return approved(b, "confirm_pick", pick=number, **fields)


def deliver(b: Books, number: str, **fields):
    """The order delivered by card; the card and the outcome."""
    return approved(b, "deliver_order", order=number, **fields)


def pick_row(b: Books, number: str) -> dict:
    """A pick list's row, with its lines' picked quantities in line order."""
    pick, line = metadata.tables["warehouse_pick"], metadata.tables["warehouse_pick_line"]
    with b.engine.connect() as conn:
        row = dict(conn.execute(select(pick).where(pick.c.company_id == b.company,
                                                   pick.c.number == number)).mappings().one())
        row["picked"] = list(conn.execute(select(line.c.picked).where(
            line.c.pick_id == row["id"]).order_by(line.c.line_no)).scalars())
    return row


def delivery_id(b: Books, number: str) -> str | None:
    with b.engine.connect() as conn:
        return conn.execute(select(st.delivery.c.id).where(st.delivery.c.company_id == b.company,
                                                           st.delivery.c.number == number)).scalar_one_or_none()


def deliveries(b: Books) -> int:
    with b.engine.connect() as conn:
        return len(conn.execute(select(st.delivery.c.id).where(st.delivery.c.company_id == b.company)).all())


def bin_stock(b: Books, item: str = "Widget") -> list[tuple[str, str, str]]:
    """The bin quantities the read shows for the item, as (what, of, value)."""
    return [a for a in amounts(read(b, "get_bin_stock", item=item)) if a[0] == "bin_qty"]


def issued(b: Books, voucher_id: str) -> list[tuple[str, str | None, str | None]]:
    """A voucher's stock issues in line order, each as (quantity, lot number, serial number)."""
    from erpclaw_stock import tables as stk

    e, lot, serial = stk.entry, stk.lot, stk.serial
    with b.engine.connect() as conn:
        rows = conn.execute(select(e.c.qty, lot.c.number, serial.c.number.label("serial")).outerjoin(
            lot, lot.c.id == e.c.lot_id).outerjoin(serial, serial.c.id == e.c.serial_id).where(
            e.c.company_id == b.company, e.c.voucher_id == voucher_id, e.c.direction == "out").order_by(
            e.c.line_no, e.c.seq)).all()
    return [(format(r.qty.normalize() if hasattr(r.qty, "normalize") else r.qty, "f"), r.number, r.serial)
            for r in rows]
