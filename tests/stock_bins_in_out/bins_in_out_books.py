"""Books for the tests of goods into and out of bins through purchases: the unassigned-rest tests' books (Main
Warehouse, the default, holding 100 Widget at 12.00), with bins A-01 and B-01 and the supplier, a purchase order
and its receipt by card, and the readers those tests share."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock_bin_rest"))

from bin_rest_books import (approved, card, fresh, ledger_lines, not_committed, places, put,  # noqa: E402,F401
                            refused, stock_lines, supplier)
from rule_books import SUPPLIER, lines  # noqa: E402,F401


def books(engine, *held: tuple[str, str]):
    """The books with bins A-01 and B-01 in Main Warehouse, each (bin, quantity) put into its bin, and the
    supplier."""
    b = fresh(engine, "Bins In Out Co")
    for code in ("A-01", "B-01"):
        approved(b, "add_bin", warehouse="Main Warehouse", code=code)
    for code, qty in held:
        put(b, "Widget", qty, code)
    supplier(b)
    return b


def ordered(b, quantity: str) -> str:
    """A purchase order for the quantity of Widget at 12.00, by card; its number."""
    _, out = approved(b, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                      lines=[{"item": "Widget", "quantity": quantity, "rate": "12.00"}])
    return out.data["number"]


def received(b, quantity: str, **line) -> str:
    """A purchase order for the quantity, received whole on one line with the line's other fields; the receipt's
    number."""
    _, out = approved(b, "receive_purchase_order", order=ordered(b, quantity),
                      lines=[{"item": "Widget", "received": quantity, **line}])
    return out.data["number"]


def returning(receipt: str, *lines: dict) -> dict:
    """The fields of a return to the supplier against the receipt."""
    return {"receipt": receipt, "lines": list(lines)}
