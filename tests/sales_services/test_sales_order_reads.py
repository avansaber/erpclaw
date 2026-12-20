"""The sales order reads used by stock and warehouse."""
from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.setup import create_company
from erpclaw_sales.tables import order
from test_plugins import plug
from conftest import IS_SQLITE_RUN

CALLER = "order_reader"
TODAY = "2026-11-15"
CUSTOMER = "Hooli"
ITEM = "Copper Wire"


@dataclass
class Orders:
    engine: object
    owner: dict
    company: str

    def play(self, action, **fields):
        card = door.act(self.engine, action, fields, self.owner)
        assert card["kind"] == "card", card
        posted = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted["data"]

    def create(self):
        return self.play("create_sales_order", customer=CUSTOMER, delivery_date="2026-11-20",
                         items=[{"item": ITEM, "quantity": "2"}])["number"]

    def row(self, number):
        with self.engine.connect() as conn:
            return conn.execute(select(order).where(
                order.c.company_id == self.company, order.c.number == number)).mappings().one()

    def read(self, service, **fields):
        with self.engine.connect() as conn:
            result = call_service(company_ctx(conn, company_id=self.company), CALLER, f"sales.{service}", fields)
        assert REGISTRY.services[f"sales.{service}"].effect == "read"
        assert [row.effect for row in REGISTRY.plugins["sales"].manifest.services if row.name == service] == ["read"]
        return result

    def foreign_order(self, monkeypatch):
        company = create_company(self.engine, "Outside sales")
        actions = (
            ("add_customer", {"name": CUSTOMER}),
            ("add_item", {"name": ITEM, "price": "10.00"}),
            ("create_sales_order", {
                "customer": CUSTOMER, "delivery_date": "2025-11-20",
                "items": [{"item": ITEM, "quantity": "1"}],
            }),
        )
        with monkeypatch.context() as old_day:
            old_day.setenv("ERPCLAW_TODAY", "2025-11-15")
            for action, fields in actions:
                card = approvals.propose(self.engine, REGISTRY.contracts[action], fields, company_id=company)
                posted = approvals.approve(self.engine, card.approval_id, card.digest)
                assert posted.status == "committed", posted.text
        return company, posted.data["number"]


@pytest.fixture
def orders(base_books, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    monkeypatch.setitem(REGISTRY.plugins, CALLER, plug(CALLER, declare={
        "uses": ["sales.order_by_number", "sales.order_states?"],
    }))
    with base_books.connect() as conn:
        company = company_ctx(conn).company_id
    return Orders(base_books, door.person(base_books), company)


def test_order_by_number_uses_the_issued_form(orders, monkeypatch):
    issued = orders.create()
    expected = {"id": orders.row(issued).id}
    assert orders.read("order_by_number", number=f"  {issued.lower()}  ") == expected
    assert orders.read("order_by_number", number=issued) == expected
    foreign = None
    if not IS_SQLITE_RUN:  # file books hold one company; no foreign order exists
        other, foreign = orders.foreign_order(monkeypatch)

    for number in ("missing", issued + "\0", issued + "\ud800") + ((foreign,) if foreign else ()):
        with pytest.raises(Refusal) as refused:
            orders.read("order_by_number", number=number)
        assert refused.value.code == "order_unknown"
    if foreign:
        with pytest.raises(Refusal) as refused:
            orders.read("order_by_number", number=foreign, company_id=other)
        assert refused.value.code == "service_input"


def test_order_states_match_exact_then_same_text(orders, monkeypatch):
    live, cancelled, complete = (orders.create() for _ in range(3))
    orders.play("cancel_sales_order", order=cancelled)
    orders.play("deliver_order", order=complete)
    orders.play("create_invoice", customer=CUSTOMER, order=complete)
    # A historical number can differ in spelling only. New cards issue uppercase numbers.
    legacy = cancelled.lower()
    legacy_row = dict(orders.row(cancelled))
    with orders.engine.begin() as conn:
        conn.execute(order.insert().values(
            **{**legacy_row, "id": new_id(), "number": legacy, "operation_key": None,
               "status": "submitted", "cancelled_at": None}))
        first = conn.execute(select(order.c.number).where(
            order.c.company_id == orders.company, order.c.number.in_([cancelled, legacy]))
            .order_by(order.c.number)).scalars().first()
    foreign = None
    if not IS_SQLITE_RUN:  # file books hold one company; no foreign order exists
        _, foreign = orders.foreign_order(monkeypatch)
    folded_live = f"  {live.lower()}  "
    folded_cancelled = f" {legacy} "
    said = [complete, cancelled, live, folded_live, legacy, folded_cancelled, legacy, "missing"] + ([foreign] if foreign else [])
    rows = orders.read("order_states", numbers=said)["rows"]
    states = {cancelled: "cancelled", legacy: "submitted"}
    expected = [
        {"said": complete, "number": complete, "status": "completed"},
        {"said": cancelled, "number": cancelled, "status": "cancelled"},
        {"said": live, "number": live, "status": "submitted"},
        {"said": folded_live, "number": live, "status": "submitted"},
        {"said": legacy, "number": legacy, "status": "submitted"},
        {"said": folded_cancelled, "number": first, "status": states[first]},
    ]
    assert sorted(rows, key=lambda row: row["said"]) == sorted(expected, key=lambda row: row["said"])
    assert orders.read("order_states", numbers=[]) == {"rows": []}
    monkeypatch.setitem(REGISTRY.plugins, "no_uses", plug("no_uses", declare={"uses": []}))
    with orders.engine.connect() as conn, pytest.raises(Refusal) as refused:
        call_service(company_ctx(conn, company_id=orders.company), "no_uses", "sales.order_states", {"numbers": said})
    assert refused.value.code == "undeclared_service"
