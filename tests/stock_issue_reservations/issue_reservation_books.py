"""Books for the issue-rule tests: a company with a warehouse, a customer, a stock item and stock on
hand, through the stock-backed sales books."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))

from sales_books import Books  # noqa: E402, F401

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402

DAY = date(2026, 1, 1)


def fresh(engine, name: str = "Issue Rule Co") -> Books:
    """A company with Main Warehouse as its default, a customer, Widget kept in stock, and 100 on hand."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "12.00", DAY)
    return b


def reserve(b: Books, **fields):
    return b.run("reserve_stock", **fields)


def ordered(b: Books, items: list, delivery_date: str = "2026-11-30") -> str:
    """A committed sales order's number."""
    _, out = b.run("create_sales_order", customer="Acme Corporation", items=items,
                   delivery_date=delivery_date)
    assert out.status == "committed", out.text
    return out.data["number"]


def refused(b: Books, contract: str, fields: dict) -> Refusal:
    """The refusal proposing the card raises."""
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts[contract], dict(fields), company_id=b.company)
    return caught.value
