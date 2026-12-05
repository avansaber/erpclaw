"""Each refusal of the price list writes, and the link written twice."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal

from price_list_books import Books


def test_unknown_item_is_refused(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with pytest.raises(Refusal) as caught:
        b.run("set_item_price", price_list="Wholesale", item="Steel Rod", rate="25.00")
    assert caught.value.code == "item_unknown"


@pytest.mark.parametrize("rate", ["abc", "", "0", "0.00", "-5.00", "25.12345", "25.00.00"])
def test_bad_rate_is_refused(engine, rate):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with pytest.raises(Refusal) as caught:
        b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate=rate)
    assert caught.value.code == "bad_amount"


def test_unknown_customer_is_refused(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Stark", price_list="Wholesale")
    assert caught.value.code == "customer_unknown"


def test_unknown_list_is_refused(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert caught.value.code == "price_list_unknown"


def test_clear_with_a_list_and_neither_are_refused(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale", clear=True)
    assert caught.value.code == "clear_both"
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli")
    assert caught.value.code == "price_list_missing"


def test_clearing_without_a_link_is_refused(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", clear=True)
    assert caught.value.code == "nothing_to_change"


def test_linking_the_same_list_twice_keeps_one_link(engine):
    from sqlalchemy import select

    from erpclaw_sales import tables as t

    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    _, again = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert again.status == "committed", again.text
    assert again.data == {"customer": "Hooli", "price_list": "Wholesale"}, again.data
    with b.engine.connect() as conn:
        rows = conn.execute(select(t.customer_price).where(
            t.customer_price.c.company_id == b.company)).mappings().all()
        assert len(rows) == 1
