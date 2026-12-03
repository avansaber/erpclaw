"""Discounts on a change: add, keep and clear, with the creation rule."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text

from erpclaw_core.common import Refusal

from change_books import Books, ensure_registered

D = Decimal


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    ensure_registered(monkeypatch)


def _discount(b: Books, number: str) -> tuple:
    with b.engine.connect() as conn:
        row = conn.execute(text(
            "SELECT discount_percent, discount_amount, total FROM sales_order"
            " WHERE company_id = :c AND number = :n"), {"c": b.company, "n": number}).mappings().one()
        return row["discount_percent"], row["discount_amount"], row["total"]


def test_add_a_percent_on_a_change(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number, discount_percent=10)
    assert card.status == "card", card.text
    labels = [label for label, _ in card.card["lines"]]
    assert "Net" in labels and "Discount" in labels and "Total" in labels
    _, out = b.run("change_sales_order", order=number, discount_percent=10)
    assert out.status == "committed", out.text
    assert out.data["total"] == "81.00"
    pct, amt, total = _discount(b, number)
    assert (str(pct), str(amt), str(total)) == ("10", "9.00", "81.00")


def test_add_a_fixed_amount_on_a_change(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    _, out = b.run("change_sales_order", order=number, discount_amount="20.00")
    assert out.status == "committed", out.text
    assert out.data["total"] == "70.00"
    pct, amt, total = _discount(b, number)
    assert (pct, str(amt), str(total)) == (None, "20.00", "70.00")


def test_a_kept_percent_is_worked_out_again_on_the_new_net(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    _, first = b.run("change_sales_order", order=number, discount_percent=10)
    assert first.data["total"] == "81.00"
    _, out = b.run("change_sales_order", order=number,
                   items=[{"item": "Circuit Board", "quantity": 2},
                          {"item": "Copper Wire", "quantity": 1}])
    assert out.status == "committed", out.text
    assert out.data["total"] == "106.20"
    pct, amt, _ = _discount(b, number)
    assert (str(pct), str(amt)) == ("10", "11.80")


def test_a_kept_fixed_amount_is_checked_again(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2},
                         {"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    _, first = b.run("change_sales_order", order=number, discount_amount="20.00")
    assert first.data["total"] == "126.00"
    _, out = b.run("change_sales_order", order=number,
                   items=[{"item": "Circuit Board", "quantity": 2}])
    assert out.status == "committed", out.text
    assert out.data["total"] == "70.00"
    pct, amt, _ = _discount(b, number)
    assert (pct, str(amt)) == (None, "20.00")


def test_clear_removes_the_discount(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    _, first = b.run("change_sales_order", order=number, discount_amount="20.00")
    assert first.data["total"] == "70.00"
    card = b.propose("change_sales_order", order=number, clear_discount=True)
    assert card.status == "card", card.text
    labels = [label for label, _ in card.card["lines"]]
    assert "Net" not in labels and "Discount" not in labels
    _, out = b.run("change_sales_order", order=number, clear_discount=True)
    assert out.status == "committed", out.text
    assert out.data["total"] == "90.00"
    assert _discount(b, number) == (None, None, "90.00")


def test_a_percent_and_an_amount_together_are_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=so.data["number"],
              discount_percent=10, discount_amount="5.00")
    assert caught.value.code == "discount_both"


def test_a_discount_with_clear_is_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=so.data["number"],
              discount_amount="5.00", clear_discount=True)
    assert caught.value.code == "discount_both"


def test_an_amount_at_or_above_the_net_is_refused(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    with pytest.raises(Refusal) as caught:
        b.run("change_sales_order", order=number, discount_amount="200.00")
    assert caught.value.code == "discount_exceeds_total"
