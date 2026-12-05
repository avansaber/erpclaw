"""Books for the reservation tests: a company with a warehouse, a customer, a stock item and stock on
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

DAY = date(2026, 1, 1)


def fresh(engine, name: str = "Reservation Co") -> Books:
    """A company with Main Warehouse as its default, a customer, Widget kept in stock, and 100 on hand."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "12.00", DAY)
    return b


def second_store(b: Books, name: str = "Leeds") -> str:
    """A second warehouse on its own inventory account."""
    return b.warehouse(name, b.stock_account("1133", "Finished Goods"))


def reserve(b: Books, **fields):
    return b.run("reserve_stock", **fields)


def release(b: Books, **fields):
    return b.run("release_reservation", **fields)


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
