"""Books for the open purchase order tests: the buying books of the receipt tests (Stark Manufacturing, USD, books
from 1 Jan 2025, today 15 Nov 2026; Elm Bearing Foundry; Circuit Board at 45.00 with 40 on hand at 30.00 and
Copper Wire at 28.00 with 60 on hand at 18.00, in Main Warehouse, the default) and the service item Freight.
Cards run through the real propose and approve path."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "purchase_receipts"))

from buying import BOARD, SUPPLIER, WIRE, WAREHOUSE, create_order, on_hand, order_status, receive  # noqa: E402,F401
from buying import rows, setup_books  # noqa: E402,F401

from erpclaw_core import accounts, door  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import company_ctx  # noqa: E402
from erpclaw_purchases import order_tables as ot  # noqa: E402

ACTION = "import_movein_open_purchase_order"
FREIGHT = "Freight"
EXPENSES = "5000"


@pytest.fixture
def books(monkeypatch):
    """The buying books with Freight, a service item at 60.00."""
    made = setup_books(monkeypatch)
    eng, owner = next(made)
    try:
        card = door.act(eng, "add_item", {"name": FREIGHT, "price": "60.00", "unit": "each", "kind": "service"},
                        owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            accounts.create_account(company_ctx(conn), number="5120", name="Freight-In", root="expense",
                                    parent=EXPENSES, account_type=None)
        yield eng, owner
    finally:
        made.close()


def open_order(items: list[dict], ref: str = "OLD-PO-7", supplier: str = SUPPLIER,
               delivery: str = "2026-11-20") -> dict:
    """The fields of one open purchase order card."""
    return {"supplier": supplier, "items": items, "delivery_date": delivery, "import_ref": ref}


BOARDS = [{"item": BOARD, "quantity": "10", "rate": "30.00"}]


def card_of(eng, owner, fields: dict) -> dict:
    card = door.act(eng, ACTION, fields, owner)
    assert card["kind"] == "card", card
    return card


def run(eng, owner, fields: dict) -> tuple[dict, dict]:
    """One card proposed and approved."""
    card = card_of(eng, owner, fields)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refused(eng, owner, fields: dict) -> dict:
    out = door.act(eng, ACTION, fields, owner)
    assert out["kind"] == "refusal", out
    return out


def values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def order_count(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(ot.purchase_order)).scalar_one()


def order_row(eng, number: str) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.number == number)).mappings().one())


def order_lines(eng, number: str) -> list[dict]:
    order = order_row(eng, number)
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(ot.purchase_order_line).where(
            ot.purchase_order_line.c.order_id == order["id"]).order_by(ot.purchase_order_line.c.line_no)).mappings()]


def posting_count(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def id_of(eng, table, name: str) -> str:
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return conn.execute(select(table.c.id).where(table.c.company_id == ctx.company_id,
                                                     table.c.name == name)).scalar_one()
