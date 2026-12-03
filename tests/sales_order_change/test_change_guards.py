"""Each refusal of a change, in guard order."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal, company_ctx

from change_books import Books, ensure_registered


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    ensure_registered(monkeypatch)


def test_an_unknown_order_is_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order="SO-2026-00999", delivery_date="2026-11-30")
    assert caught.value.code == "order_unknown"


def test_an_order_with_any_delivery_names_its_first_delivery(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Hooli",
                  items=[{"item": "Copper Wire", "quantity": 6}], delivery_date="2026-11-20")
    number = so.data["number"]
    _, done = b.run("deliver_order", order=number, items=[{"item": "Copper Wire", "quantity": 2}])
    assert done.status == "committed", done.text
    first = done.data["number"]
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=number, delivery_date="2026-11-30")
    assert caught.value.code == "order_delivered"
    assert first in caught.value.message
    assert number in caught.value.message


def test_a_change_that_changes_nothing_is_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=number,
              items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    assert caught.value.code == "nothing_to_change"
    assert number in caught.value.message


def test_a_cancelled_order_is_refused_as_a_unit(engine, monkeypatch):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    from erpclaw_sales import order_change as oc
    from erpclaw_sales import stock_sales as ss

    real_find = ss.find_order

    def _cancelled(ctx, said):
        row = real_find(ctx, said)
        return {**row, "status": "cancelled"}

    monkeypatch.setattr(ss, "find_order", _cancelled)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        inp = oc.ChangeSalesOrder(order=number, delivery_date="2026-11-30")
        with pytest.raises(Refusal) as caught:
            oc._resolve_change(ctx, inp)
    assert caught.value.code == "order_cancelled"
    assert number in caught.value.message


def test_an_item_blocked_for_sale_is_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00", status="blocked_sale")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=number,
              items=[{"item": "Circuit Board", "quantity": 2},
                     {"item": "Copper Wire", "quantity": 1}])
    assert caught.value.code == "item_blocked"
    assert "Copper Wire" in caught.value.message
    assert caught.value.data["field"] == "items.1.item"
    with b.engine.connect() as conn:
        total = conn.execute(text("SELECT total FROM sales_order WHERE company_id = :c AND number = :n"),
                             {"c": b.company, "n": number}).scalar_one()
        assert str(total) == "90.00"
