"""Books for the open-order tests: one company alone in fresh books, with Main Warehouse as its default,
Acme Corporation, Initech and Hooli, Copper Wire at 28.00 with 60 on hand at 18.00 and Circuit Board at
45.00 with 40 on hand at 30.00, through the stock-backed sales books. Cards run through the real propose
and approve path."""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))
sys.path.insert(0, str(TESTS / "sales_returns"))

from sales_books import Books  # noqa: E402
from sales_return_books import deliver  # noqa: E402,F401  (a delivery of the order, through its card)

from conftest import drop_everything, empty_books  # noqa: E402
from erpclaw_core import approvals  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import Refusal, company_ctx  # noqa: E402
from erpclaw_core.plugins import REGISTRY, load_plugins  # noqa: E402
from erpclaw_sales import tables as t  # noqa: E402
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders  # noqa: E402

D = Decimal
DAY = date(2026, 11, 15)
ACTION = "import_movein_open_order"


def fresh(engine, name: str = "Open Orders Co") -> Books:
    """The company: its warehouse, its three customers and two stocked items."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", default=True)
    for customer in ("Acme Corporation", "Initech", "Hooli"):
        b.customer(customer)
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    b.receive("Copper Wire", "Main Warehouse", "60", "18.00", date(2026, 1, 1))
    b.receive("Circuit Board", "Main Warehouse", "40", "30.00", date(2026, 1, 1))
    return b


@pytest.fixture
def books(monkeypatch):
    """Fresh books holding only the company of `fresh`, on 15 Nov 2026."""
    load_plugins()
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    eng = empty_books()
    try:
        yield fresh(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def open_order(customer: str, items: list[dict], ref: str, delivery: str = "2026-11-20") -> dict:
    """The fields of one open-order card."""
    return {"customer": customer, "items": items, "delivery_date": delivery, "import_ref": ref}


def run(b: Books, contract: str, args: dict):
    """One card proposed and approved; the card and the outcome, both checked."""
    card, out = b.run(contract, **args)
    assert card.status == "card", (contract, card.status, card.text)
    assert out.status == "committed", (contract, out.status, out.text)
    return card, out


def refused(b: Books, contract: str, args: dict) -> Refusal:
    """The refusal proposing the card raises."""
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts[contract], dict(args), company_id=b.company)
    return caught.value


def figures(card) -> dict:
    """The card's line labels with their figure values."""
    return {label: [a["value"] for a in card.card["amounts"]
                    if a.get("where") == "lines" and a.get("label") == label]
            for label, _ in card.card["lines"]}


def books_amounts(card) -> list[str]:
    return sorted(a["value"] for a in card.card["amounts"] if a.get("where") == "books")


def listed(b: Books, status: str = "all") -> dict:
    """The list of sales orders, as the read gives it."""
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=DAY)
        return LIST_CONTRACT.run(ctx, ListSalesOrders(status=status)).data


def order_row(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(t.order).where(
            t.order.c.company_id == b.company, t.order.c.number == number)).mappings().one())


def postings(b: Books) -> list[tuple[str, str]]:
    """Every posting of the company: (voucher type, voucher id)."""
    with b.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(select(m.posting.c.voucher_type, m.posting.c.voucher_id).where(
            m.posting.c.company_id == b.company).order_by(m.posting.c.voucher_type))]
