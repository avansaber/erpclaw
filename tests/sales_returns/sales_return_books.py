"""Books for the sales return tests: a company with a warehouse, a customer, stock items and stock on
hand, through the stock-backed sales books."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))

from sales_books import Books  # noqa: E402

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402

DAY = date(2026, 11, 15)


def fresh(engine, name: str = "Return Co") -> Books:
    """A company with Main Warehouse as its default, Hooli, Copper Wire at 28.00 with 100 on hand at
    18.00, Circuit Board at 45.00 with 100 on hand at 30.00, and Motor Housing Unit at 120.00 with 20
    on hand at 66.00."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Hooli")
    b.customer("Initech")
    b.customer("Wayne Enterprises")
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    b.item("Motor Housing Unit", "120.00")
    b.receive("Copper Wire", "Main Warehouse", "100", "18.00", date(2026, 1, 1))
    b.receive("Circuit Board", "Main Warehouse", "100", "30.00", date(2026, 1, 1))
    b.receive("Motor Housing Unit", "Main Warehouse", "20", "66.00", date(2026, 1, 1))
    return b


def order(b: Books, customer: str = "Hooli", item: str = "Copper Wire", qty: str = "6",
          delivery: str = "2026-11-16") -> str:
    """A committed sales order of one line; its number."""
    _, out = b.run("create_sales_order", customer=customer, items=[{"item": item, "quantity": qty}],
                   delivery_date=delivery)
    assert out.status == "committed", out.text
    return out.data["number"]


def deliver(b: Books, number: str, item: str | None = None, qty: str | None = None) -> str:
    """A committed delivery of the order: the rest when no item is named, else the quantity asked; its
    number."""
    if item is None:
        _, out = b.run("deliver_order", order=number)
    else:
        _, out = b.run("deliver_order", order=number, items=[{"item": item, "quantity": qty}])
    assert out.status == "committed", out.text
    return out.data["number"]


def returns(b: Books, delivery: str, item: str | None = None, qty: str | None = None,
            everything: bool = False, **extra):
    """A committed return against the delivery; the card and the outcome."""
    args: dict = {"delivery": delivery}
    if everything:
        args["everything"] = True
    else:
        assert item is not None and qty is not None
        args["items"] = [{"item": item, "quantity": qty}]
    args.update(extra)
    card, out = b.run("record_sales_return", **args)
    assert out.status == "committed", out.text
    return card, out


def refused(b: Books, contract: str, fields: dict) -> Refusal:
    """The refusal proposing the card raises."""
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts[contract], dict(fields), company_id=b.company)
    return caught.value


def figures(card) -> dict:
    """The card's row labels with their figure values."""
    return {label: [a["value"] for a in card.card["amounts"]
                    if a.get("where") == "lines" and a.get("label") == label]
            for label, _ in card.card["lines"]}
