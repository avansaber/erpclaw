"""A stale card, the approval amount and the replay by key."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY

from change_books import Books, ensure_registered


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    ensure_registered(monkeypatch)


def test_a_second_change_makes_the_first_card_stale(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    first = b.propose("change_sales_order", order=number,
                      items=[{"item": "Circuit Board", "quantity": 2},
                             {"item": "Copper Wire", "quantity": 1}])
    assert first.status == "card", first.text
    _, second = b.run("change_sales_order", order=number, delivery_date="2026-11-30")
    assert second.status == "committed", second.text
    out = approvals.approve(engine, first.approval_id, first.digest)
    assert out.status == "superseded", out.text


def test_the_preview_declares_the_new_total(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    from erpclaw_sales import order_change as oc

    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        inp = oc.ChangeSalesOrder(order=number, items=[
            oc.ChangeItem(item="Circuit Board", quantity=Decimal(2)),
            oc.ChangeItem(item="Copper Wire", quantity=Decimal(1))])
        preview = oc.preview_change(ctx, inp)
    assert preview.card.title == "Change a sales order"
    contract = REGISTRY.contracts["change_sales_order"]
    assert contract.amounts == ("total",)
    assert contract.moves_money is False
    assert "change_sales_order" in oc.DECLARES["approval_amounts"]
    place = oc.DECLARES["tool_areas"]["change_sales_order"]
    assert (place.area, place.place) == ("quotes_orders", 110)
    assert preview.needs is not None
    assert str(preview.needs.amount) == "118.00"


def test_the_replay_by_key_returns_the_change(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number,
                     items=[{"item": "Circuit Board", "quantity": 2},
                            {"item": "Copper Wire", "quantity": 1}],
                     delivery_date="2026-11-25")
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    from erpclaw_sales import order_change as oc

    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        back = oc.change_by_key(ctx, card.operation_key)
    assert back is not None
    assert back.data == {"number": number, "total": "118.00", "revision": 2}
    assert "revision 2" in back.text
