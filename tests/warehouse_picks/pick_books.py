"""Books for the pick list tests: a company with Main Warehouse as its default, three customers, Widget kept in
stock with 100 on hand at 12.00, through the stock-backed sales books; orders made by card; and the readers the bin
tests already share."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_bins"))

from bin_books import (DAY, amounts, approved, card, figures, fresh as bin_fresh, ledger_lines, lines,  # noqa: E402,F401
                       read, refused)
from sales_books import Books  # noqa: E402

from erpclaw_warehouse import tables as t  # noqa: E402

DELIVERY = date(2026, 11, 20)
CUSTOMERS = ("Acme Corporation", "Hooli", "Initech")


def fresh(engine, name: str = "Pick Co") -> Books:
    """The bin tests' books (100 Widget at 12.00 in Main Warehouse) with three customers."""
    b = bin_fresh(engine, name)
    for customer in CUSTOMERS:
        b.customer(customer)
    return b


def order(b: Books, customer: str, *items: tuple[str, str]) -> str:
    """A sales order made and approved by card; its number."""
    _, out = approved(b, "create_sales_order", customer=customer, delivery_date=DELIVERY.isoformat(),
                      items=[{"item": item, "quantity": qty} for item, qty in items])
    return out.data["number"]


def pick(b: Books, number: str, **fields):
    """A pick list made and approved for the order; the card and the outcome."""
    return approved(b, "make_pick_list", order=number, **fields)


SUPPLIER = "Elm Bearing Foundry"


def tracked_item(b: Books, name: str, **marks) -> None:
    """A stock item added by card, with its marks (lot_tracked, serial_tracked), and the supplier the goods come
    from, once."""
    if SUPPLIER not in b.ids:
        approved(b, "add_supplier", name=SUPPLIER)
        b.ids[SUPPLIER] = SUPPLIER
    approved(b, "add_item", name=name, price="8.00", kind="stock", valuation_method="fifo", **marks)


def receive_goods(b: Books, item: str, qty: str, rate: str, **line) -> None:
    """Goods received by card into Main Warehouse from the supplier, not billed yet, with the line's lot, expiry
    or serials."""
    approved(b, "record_goods_received", supplier=SUPPLIER, settlement="still_owed", warehouse="Main Warehouse",
             lines=[{"item": item, "quantity": qty, "rate": rate, **line}])


def mark_done(b: Books, number: str) -> None:
    """The pick list marked done as the books' owner. The delivery that carries a pick marks it done; these tests
    need a done list without delivering it."""
    with b.engine.begin() as conn:
        conn.execute(t.pick.update().where(t.pick.c.company_id == b.company, t.pick.c.number == number).values(
            status="done"))
