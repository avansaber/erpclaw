"""Books for the packing tests: the confirm tests' books (Main Warehouse, the default, holding 100 Widget at 12.00,
and three customers), a confirmed pick made in one step, and readers for a pick's packages and the stock figures."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_pick_delivery"))

from pick_delivery_books import (DAY, amounts, approved, binned, card, confirm, deliver, figures,  # noqa: E402,F401
                                 fresh, ledger_lines, lines, order, pick, pick_row, read, receive_goods, refused,
                                 tracked_item)
from sales_books import Books  # noqa: E402
from sqlalchemy import select  # noqa: E402

from erpclaw_warehouse import tables as t  # noqa: E402

NOTHING = "Nothing posts to the books: packing moves no stock."


def picked(b: Books, customer: str, *items: tuple[str, str], **confirm_fields) -> str:
    """An order of the items, its pick list made and confirmed by card; the pick list's number."""
    number = order(b, customer, *items)
    made = pick(b, number)[1].data["number"]
    confirm(b, made, **confirm_fields)
    return made


def pack(b: Books, number: str, *lines_: tuple[str, str], **fields):
    """The pick's goods packed by card; the card and the outcome."""
    return approved(b, "pack_pick", pick=number, lines=[{"item": i, "quantity": q} for i, q in lines_], **fields)


def packages(b: Books) -> list[dict]:
    """The company's packages in number order, each with its lines as (item id, lot id, quantity)."""
    with b.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(t.package).where(t.package.c.company_id == b.company).order_by(
            t.package.c.number)).mappings()]
        for row in rows:
            row["lines"] = [tuple(r) for r in conn.execute(select(
                t.package_line.c.item_id, t.package_line.c.lot_id, t.package_line.c.qty).where(
                t.package_line.c.package_id == row["id"]).order_by(t.package_line.c.id))]
    return rows


def stock_figures(b: Books, item: str = "Widget") -> list[tuple[str, str, str]]:
    """What the stock list shows of the item: its on hand, available and value, and the totals."""
    return amounts(read(b, "list_stock", item=item))


def slip(b: Books, number: str):
    return read(b, "get_packing_slip", pick=number)
