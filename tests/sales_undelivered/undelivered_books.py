"""Books for the undelivered-lines tests: a fresh company, its customers, items kept in stock, a
warehouse on its own inventory account, and stock received through the stock plugin's explicit trusted path."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from conftest import IS_SQLITE_RUN, empty_books, holds_a_company

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_sales import tables as t
from erpclaw_stock import service as stock
from erpclaw_stock.service import Trusted

D = Decimal


class Books:
    """One company's books, with names mapped to ids."""

    def __init__(self, engine, name: str = "Undelivered Co"):
        if IS_SQLITE_RUN and holds_a_company(engine):
            engine = empty_books()
        self.engine = engine
        self.company = create_company(engine, f"{name} {new_id()[:8]}")
        self.ids: dict[str, str] = {}

    def ctx(self, conn, day: date | None = None):
        return company_ctx(conn, company_id=self.company, business_date=day)

    def customer(self, name: str) -> str:
        with self.engine.begin() as conn:
            self.ids[name] = new_id()
            conn.execute(m.party.insert().values(id=self.ids[name], company_id=self.company, kind="customer",
                                                 name=name))
        return self.ids[name]

    def stock_account(self, number: str, name: str) -> str:
        with self.engine.begin() as conn:
            parent = conn.execute(select(m.account.c.parent_id).where(
                m.account.c.company_id == self.company, m.account.c.account_type == "stock").order_by(
                m.account.c.number)).scalars().first()
            aid = new_id()
            conn.execute(m.account.insert().values(id=aid, company_id=self.company, number=number, name=name,
                                                   root_type="asset", account_type="stock", is_group=False,
                                                   parent_id=parent, normal_side="debit"))
        return aid

    def warehouse(self, name: str, account: str | None = None, default: bool = False) -> str:
        with self.engine.begin() as conn:
            self.ids[name] = stock.create_warehouse(self.ctx(conn), name, account, default=default)
        return self.ids[name]

    def item(self, name: str, rate: str, default_warehouse: str | None = None) -> str:
        with self.engine.begin() as conn:
            iid = new_id()
            conn.execute(m.item.insert().values(id=iid, company_id=self.company, name=name, unit="unit",
                                                standard_rate=rate))
            stock.make_stock_item(self.ctx(conn), iid, "moving_average", default_warehouse)
        self.ids[name] = iid
        return iid

    def receive(self, item: str, warehouse: str, qty: str, rate: str, when: date) -> None:
        trusted = Trusted("the undelivered-lines tests' starting stock")
        with self.engine.begin() as conn:
            ctx = self.ctx(conn)
            stock.receive(ctx, f"pr-{new_id()[:8]}", self.ids[item], self.ids[warehouse], qty, rate, when,
                          trusted=trusted)
            trusted.verify(ctx)

    def run(self, contract: str, **args) -> approvals.Outcome:
        card = approvals.propose(self.engine, REGISTRY.contracts[contract], args, company_id=self.company)
        return card, approvals.approve(self.engine, card.approval_id, card.digest)


def stocked(engine, monkeypatch, day: str = "2026-11-15") -> Books:
    """Books with one customer, one item at 28.00 with 100 on hand, pinned on the given day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    b = Books(engine)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main Warehouse", "100", "18.00", date(2026, 1, 1))
    return b


def order(b: Books, customer: str = "Hooli", qty: int | str = 6, delivery: str = "2026-11-20",
          item: str = "Copper Wire", items: list | None = None) -> str:
    """A committed sales order; returns its number."""
    lines = items if items is not None else [{"item": item, "quantity": qty}]
    _, out = b.run("create_sales_order", customer=customer, items=lines, delivery_date=delivery)
    assert out.status == "committed", out.text
    return out.data["number"]


def deliver(b: Books, number: str, qty: int | str | None = None, item: str = "Copper Wire"):
    """A committed delivery of the order: all that is left, or the quantity asked."""
    args = {"order": number} if qty is None else {"order": number, "items": [{"item": item, "quantity": qty}]}
    _, out = b.run("deliver_order", **args)
    assert out.status == "committed", out.text
    return out


def cancel(b: Books, number: str):
    """A committed cancel of the order."""
    _, out = b.run("cancel_sales_order", order=number)
    assert out.status == "committed", out.text
    return out


def order_id(b: Books, number: str) -> str:
    """The order's id for its number."""
    with b.engine.connect() as conn:
        return conn.execute(select(t.order.c.id).where(
            t.order.c.company_id == b.company, t.order.c.number == number)).scalar_one()
