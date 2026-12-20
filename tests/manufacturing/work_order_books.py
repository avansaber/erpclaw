"""Books for the work-order tests: the kit books (the demo books with Main Warehouse) with more stock items kept by
FIFO, a supplier the goods are received from by card, and the readers the work-order tests share: an order's
stored row, its traveler through the documents hub, the open-orders report and a card's approval amount."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.db import metadata, read_only
from erpclaw_core.documents import registry
from erpclaw_manufacturing import tables as t

from kit_books import MAIN, Kits  # tests/manufacturing is on the path

D = Decimal
SUPPLIER = "Northwind Parts"


class Shop(Kits):
    """The kit books with the named stock items added by card, and the supplier that sells them."""

    def __init__(self, engine, *items: str):
        super().__init__(engine)
        self.play("add_supplier", name=SUPPLIER)
        for name in items:
            self.stock_item(name)

    def stock_item(self, name: str, **marks) -> None:
        self.play("add_item", name=name, price="1.00", kind="stock", valuation_method="fifo", **marks)
        with self.engine.connect() as conn:
            self.ids[name] = self.item_id(conn, name)

    def received(self, name: str, qty: str, rate: str, **line) -> None:
        """Goods received by card into Main Warehouse from the supplier today, still owed."""
        self.play("record_goods_received", supplier=SUPPLIER, settlement="still_owed", warehouse=MAIN,
                  lines=[{"item": name, "quantity": qty, "rate": rate, **line}])

    def order(self, item: str, quantity: str, **fields) -> str:
        """A work order made by card; its number."""
        return self.play("create_work_order", item=item, quantity=quantity, **fields)["data"]["number"]

    def released(self, item: str, quantity: str, **fields) -> str:
        number = self.order(item, quantity, **fields)
        self.play("release_work_order", order=number)
        return number

    def order_row(self, number: str) -> dict:
        with self.engine.connect() as conn:
            return dict(conn.execute(select(t.work_order).where(t.work_order.c.number == number)).mappings().one())

    def completions(self, number: str) -> int:
        order = self.order_row(number)
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(t.work_order_completion).where(
                t.work_order_completion.c.order_id == order["id"])).scalar_one()

    def traveler(self, number: str):
        """The order's traveler as the documents hub resolves its number."""
        with read_only(self.engine) as conn:
            return registry.resolve(self.ctx(conn), number)

    def open_orders(self) -> dict:
        return self.read("get_report", report="mfg_open_orders")["data"]

    def balance(self, number: str) -> Decimal:
        """An account's balance as the account balances report gives it."""
        rows = self.read("get_report", report="account_balances")["data"]["rows"]
        return D(next(r["balance"] for r in rows if r["number"] == number))

    def needs(self, card: dict) -> dict:
        """What the stored card states its approver needs: its approval amount, if any."""
        with self.engine.connect() as conn:
            raw = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card["card_id"])).scalar_one()
        return json.loads(raw).get("needs") or {}

    def entries(self) -> int:
        """Every stock ledger entry and ledger line of the company: a count that moves with any write."""
        with self.engine.connect() as conn:
            entry = metadata.tables["stock_ledger_entry"]
            stock = conn.execute(select(func.count()).select_from(entry).where(
                entry.c.company_id == self.company)).scalar_one()
            lines = conn.execute(select(func.count()).select_from(m.ledger_entry).where(
                m.ledger_entry.c.company_id == self.company)).scalar_one()
        return stock + lines


__all__ = ["D", "MAIN", "SUPPLIER", "Shop"]
