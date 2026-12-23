"""A tax claimed on a bill for goods that came in at the full price shows as a price difference, a gain.

The goods are in stock at the full price, so the claimed tax does not come off their value.
Each history ends with price variance, the stock value and the tax account read from the books.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from test_goods_included_tax import RECEIVED, ROD, VARIANCE, Books


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made


def test_a_tax_named_on_a_bill_after_goods_of_a_0_percent_day_is_a_gain_and_stock_keeps_the_tax(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    number = books.order("10", "RED")
    books.receive(number)
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    books.bill(number, taxes=["RED"])

    assert books.balance(VARIANCE) == -Decimal("10.00")
    assert books.on_hand() == (Decimal("10"), Decimal("110.00"))
    assert books.balance("Tax payable — RED") == Decimal("10.00")
    assert books.balance(RECEIVED) == 0


def test_a_tax_named_on_a_bill_after_goods_of_an_order_with_no_tax_is_a_gain_and_stock_keeps_the_tax(books):
    number = books.order("10")
    books.receive(number)

    books.bill(number, taxes=["INCL10"])

    assert books.balance(VARIANCE) == -Decimal("10.00")
    assert books.on_hand() == (Decimal("10"), Decimal("110.00"))
    assert books.balance("Tax payable — INCL10") == Decimal("10.00")
    assert books.balance(RECEIVED) == 0
