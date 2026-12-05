"""Made-up buying books for the receipt tests: company, supplier, stock items,
one warehouse and opening stock, as the worked buying stories do.
"""
from __future__ import annotations

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
WAREHOUSE = "Main Warehouse"
DELIVERY = "2026-11-20"


def setup_books(monkeypatch):
    """Empty books with the supplier, two stock items and opening on hand."""
    from erpclaw_stock import service as stock
    from erpclaw_core import models as m
    from sqlalchemy import select

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Stark Manufacturing", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (
                ("add_supplier", {"name": SUPPLIER}),
                ("add_item", {"name": BOARD, "price": "45.00", "unit": "each"}),
                ("add_item", {"name": WIRE, "price": "28.00", "unit": "each"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", (action, card)
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            stock.create_warehouse(ctx, WAREHOUSE, default=True)
            for name in (BOARD, WIRE):
                item = conn.execute(select(m.item.c.id).where(
                    m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one()
                stock.make_stock_item(ctx, item, "fifo")
        card = door.act(eng, "record_opening_stock", {"lines": [
            {"item": BOARD, "warehouse": WAREHOUSE, "quantity": "40", "rate": "30.00"},
            {"item": WIRE, "warehouse": WAREHOUSE, "quantity": "60", "rate": "18.00"}]}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def rows(card):
    return {row["label"]: row for row in card["rows"]}


def create_order(eng, owner, lines, delivery_date=DELIVERY, supplier=SUPPLIER):
    card = door.act(eng, "create_purchase_order", {
        "supplier": supplier, "delivery_date": delivery_date, "lines": lines}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"], card, posted


def receive_card(eng, owner, order, lines, warehouse=None, date=None):
    fields = {"order": order, "lines": lines}
    if warehouse is not None:
        fields["warehouse"] = warehouse
    if date is not None:
        fields["date"] = date
    card = door.act(eng, "receive_purchase_order", fields, owner)
    assert card["kind"] == "card", card
    return card


def receive(eng, owner, order, lines, warehouse=None, date=None):
    card = receive_card(eng, owner, order, lines, warehouse, date)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def cancel_card(eng, owner, receipt, date=None):
    fields = {"receipt": receipt}
    if date is not None:
        fields["date"] = date
    card = door.act(eng, "cancel_purchase_receipt", fields, owner)
    assert card["kind"] == "card", card
    return card


def cancel(eng, owner, receipt, date=None):
    card = cancel_card(eng, owner, receipt, date)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def order_status(eng, number):
    from sqlalchemy import select

    from erpclaw_purchases.order_tables import purchase_order

    with eng.connect() as conn:
        return conn.execute(select(purchase_order.c.status).where(
            purchase_order.c.number == number)).scalar_one()


def on_hand(eng, owner, item):
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_core.money import fmt_qty, to_decimal
    from erpclaw_stock import service as stock

    with eng.connect() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == item)).scalar_one()
        out = stock.stock_on_hand(ctx, item_id, None)
    return fmt_qty(sum((to_decimal(w["qty"]) for w in out["warehouses"]), Decimal(0)))
