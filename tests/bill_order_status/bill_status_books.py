"""Made-up books for the order status tests of the bill paths.

Every step goes through its real card at the door: the order, the receipt,
the bill (submitted or kept as a draft), its submit, its cancel, a supplier
credit and a cover. Each test reads the order's stored status after each
card, as the order list and `get_purchase_order` show it.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import order_tables as ot

TODAY = "2026-11-15"
ELM = "Elm Bearing Foundry"
CITY = "City Power"
BOARD = "Circuit Board"
FREIGHT = "Freight"
WAREHOUSE = "Main Warehouse"
DELIVERY = "2026-11-20"
EXPENSE = "Electricity"


class Desk:
    """One test's books and the person who approves each card."""

    def __init__(self, eng, owner):
        self.eng = eng
        self.owner = owner

    def card(self, action: str, fields: dict) -> dict:
        card = door.act(self.eng, action, fields, self.owner)
        assert card["kind"] == "card", card
        return card

    def post(self, action: str, fields: dict) -> dict:
        card = self.card(action, fields)
        posted = door.approve(self.eng, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted

    def order(self, supplier: str, lines: list[dict]) -> str:
        return self.post("create_purchase_order", {
            "supplier": supplier, "delivery_date": DELIVERY, "lines": lines})["data"]["number"]

    def receive(self, order: str, item: str, quantity: str) -> str:
        return self.post("receive_purchase_order", {
            "order": order, "warehouse": WAREHOUSE,
            "lines": [{"item": item, "received": quantity}]})["data"]["number"]

    def goods_bill(self, order: str, quantity: str, *, submit: bool = True) -> str:
        return self.post("record_bill", {
            "supplier": ELM, "submit": submit,
            "lines": [{"item": BOARD, "quantity": quantity, "order": order}]})["data"]["number"]

    def submit(self, bill: str) -> dict:
        return self.post("submit_bill", {"bill": bill})

    def cancel(self, bill: str) -> dict:
        return self.post("cancel_bill", {"bill": bill})

    def credit(self, bill: str, quantity: str) -> str:
        return self.post("record_supplier_credit", {
            "bill": bill, "lines": [{"item": BOARD, "quantity": quantity}]})["data"]["number"]

    def status(self, order: str) -> str:
        with self.eng.connect() as conn:
            return conn.execute(select(ot.purchase_order.c.status).where(
                ot.purchase_order.c.number == order)).scalar_one()

    def bill_status(self, bill: str) -> str:
        from erpclaw_purchases import tables as t

        with self.eng.connect() as conn:
            return conn.execute(select(t.purchase_bill.c.status).where(
                t.purchase_bill.c.number == bill)).scalar_one()


@pytest.fixture
def desk(monkeypatch):
    """Fresh books with Elm and City Power, Circuit Board in stock in the main warehouse, and the Freight
    service."""
    from erpclaw_stock import service as stock

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        books = Desk(eng, door.person(eng))
        books.post("set_up_company", {"name": "Status Test Co", "currency": "USD", "fiscal_year_start_month": 1,
                                      "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        for supplier in (ELM, CITY):
            books.post("add_supplier", {"name": supplier})
        books.post("add_item", {"name": BOARD, "price": "45.00", "unit": "each"})
        books.post("add_item", {"name": FREIGHT, "price": "60.00", "unit": "each", "kind": "service"})
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            stock.create_warehouse(ctx, WAREHOUSE, default=True)
            item = conn.execute(select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == BOARD)).scalar_one()
            stock.make_stock_item(ctx, item, "fifo")
        yield books
    finally:
        drop_everything(eng)
        eng.dispose()
