"""A receipt that names no warehouse puts each line's goods into its order line's warehouse;
a named warehouse still wins for every line."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from buying import BOARD, DELIVERY, SUPPLIER, WAREHOUSE, create_order, receive, rows, setup_books
from erpclaw_core.common import company_ctx

pytestmark = pytest.mark.usefixtures("every_feature")

BACK = "Back Store"


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _add_warehouse(eng, name):
    from erpclaw_stock import service as stock

    with eng.begin() as conn:
        return stock.create_warehouse(company_ctx(conn), name)


def _on_hand(eng, item, warehouse):
    from erpclaw_core import models as m
    from erpclaw_core.money import fmt_qty
    from erpclaw_stock import service as stock
    from erpclaw_stock import tables as t

    with eng.connect() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == item)).scalar_one()
        wid = conn.execute(select(t.warehouse.c.id).where(
            t.warehouse.c.company_id == ctx.company_id,
            t.warehouse.c.name == warehouse)).scalar_one()
        out = stock.stock_on_hand(ctx, item_id, wid)
    return fmt_qty(sum((Decimal(w["qty"]) for w in out["warehouses"]), Decimal(0)))


def _receipt_warehouse_name(eng, number):
    from erpclaw_purchases.order_tables import purchase_receipt
    from erpclaw_stock import tables as t

    with eng.connect() as conn:
        wid = conn.execute(select(purchase_receipt.c.warehouse_id).where(
            purchase_receipt.c.number == number)).scalar_one()
        return conn.execute(select(t.warehouse.c.name).where(
            t.warehouse.c.id == wid)).scalar_one()


def _filled_warehouse(card):
    return [p for p in card["filled_in"] if p["field"] == "warehouse"]


def test_an_unnamed_receipt_follows_the_order_line(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00", "warehouse": BACK}])
    card, posted = receive(eng, owner, number, [{"item": BOARD, "received": "10"}])
    assert posted["kind"] == "posted", posted
    assert _on_hand(eng, BOARD, BACK) == "10"
    assert _on_hand(eng, BOARD, WAREHOUSE) == "40"
    assert rows(card)["Warehouse"]["value"] == BACK
    assert _receipt_warehouse_name(eng, posted["data"]["number"]) == BACK
    filled = _filled_warehouse(card)
    assert [(p["value"], p["why"]) for p in filled] == [(BACK, "order")]
    assert filled[0]["text"] == "Back Store: you did not name a warehouse, so the order's is used."


def test_a_named_receipt_warehouse_wins_over_the_order_line(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00", "warehouse": BACK}])
    card, posted = receive(eng, owner, number, [{"item": BOARD, "received": "10"}],
                           warehouse=WAREHOUSE)
    assert posted["kind"] == "posted", posted
    assert _on_hand(eng, BOARD, WAREHOUSE) == "50"
    assert _on_hand(eng, BOARD, BACK) == "0"
    assert _filled_warehouse(card) == []
    assert _receipt_warehouse_name(eng, posted["data"]["number"]) == WAREHOUSE
