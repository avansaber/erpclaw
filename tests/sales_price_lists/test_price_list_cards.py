"""A rate set on a list, a customer linked to it, and the orders that follow: the listed customer prices at
the list rate with the list named on the card, and a customer with no list prices at the standard rate."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core.common import Refusal, company_ctx

from erpclaw_sales import price_lists as price_lists_mod
from erpclaw_sales import tables as t
from erpclaw_sales.orders import CreateSalesOrder, preview_sales_order

from price_list_books import Books

D = Decimal


def _rate_figures(preview) -> list[str]:
    return [a.value for a in preview.card.amounts if a.label == "Rate"]


def _filled(preview) -> list[tuple[str, str]]:
    return [(e["field"], e["value"]) for e in preview.card.filled_in]


def _lines(preview) -> list[tuple[str, str]]:
    return list(preview.card.lines)


def test_set_rate_card_figures_result_and_stored_rows(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        preview = price_lists_mod.preview_item_price(
            ctx, price_lists_mod.SetItemPrice(price_list="Wholesale", item="Copper Wire", rate="25.00"))
    assert ("Price list", "Wholesale") in _lines(preview)
    assert ("Item", "Copper Wire") in _lines(preview)
    assert ("Rate", "25.00 USD") in _lines(preview)
    assert any(label == "New list" for label, _ in _lines(preview)), _lines(preview)
    assert _rate_figures(preview) == ["25.00"]
    assert _filled(preview) == []
    assert preview.card.books == ["Nothing is posted."]
    card, out = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert out.status == "committed", out.text
    assert out.data == {"price_list": "Wholesale", "item": "Copper Wire", "rate": "25.00"}, out.data
    with b.engine.connect() as conn:
        stored_list = dict(conn.execute(select(t.price_list).where(
            t.price_list.c.company_id == b.company)).mappings().one())
        assert (stored_list["name"], stored_list["currency"]) == ("Wholesale", "USD")
        stored = dict(conn.execute(select(t.item_price).where(
            t.item_price.c.company_id == b.company)).mappings().one())
        assert stored["rate"] == D("25.00")
        assert stored["price_list_id"] == stored_list["id"]
    with b.engine.connect() as conn:
        replay = price_lists_mod.item_price_by_key(b.ctx(conn), card.operation_key)
    assert replay is not None
    assert replay.data == {"price_list": "Wholesale", "item": "Copper Wire", "rate": "25.00"}


def test_link_card_result_and_stored_link(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        preview = price_lists_mod.preview_customer_price(
            ctx, price_lists_mod.SetCustomerPriceList(customer="Hooli", price_list="Wholesale"))
    assert ("Customer", "Hooli") in _lines(preview)
    assert ("Price list", "Wholesale") in _lines(preview)
    assert preview.card.amounts == []
    assert _filled(preview) == []
    assert preview.card.books == ["Nothing is posted."]
    card, out = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert out.status == "committed", out.text
    assert out.data == {"customer": "Hooli", "price_list": "Wholesale"}, out.data
    with b.engine.connect() as conn:
        link = dict(conn.execute(select(t.customer_price).where(
            t.customer_price.c.company_id == b.company)).mappings().one())
        assert conn.execute(select(t.price_list.c.name).where(
            t.price_list.c.id == link["price_list_id"])).scalar_one() == "Wholesale"
    with b.engine.connect() as conn:
        replay = price_lists_mod.customer_price_by_key(b.ctx(conn), card.operation_key)
    assert replay is not None
    assert replay.data == {"customer": "Hooli", "price_list": "Wholesale"}


def test_listed_order_prices_at_the_list_rate_and_names_it(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    with b.engine.connect() as conn:
        preview = preview_sales_order(b.ctx(conn), CreateSalesOrder(
            customer="Hooli", items=[{"item": "Copper Wire", "quantity": 4}],
            delivery_date=date(2026, 11, 20)))
    assert ("Item", "4 x Copper Wire @ 25.00 = 100.00") in _lines(preview)
    assert ("Total", "100.00 USD") in _lines(preview)
    assert _filled(preview) == [("items.0.price_list", "Wholesale")]
    _, out = b.run("create_sales_order", customer="Hooli",
                   items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert out.status == "committed", out.text
    assert out.data["total"] == "100.00", out.data
    with b.engine.connect() as conn:
        line = dict(conn.execute(text(
            "SELECT rate, amount FROM sales_order_line WHERE company_id = :c"),
            {"c": b.company}).mappings().one())
        assert (line["rate"], line["amount"]) == ("25.00", "100.00")


def test_unlisted_order_prices_at_the_standard_rate_with_no_pair(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Copper Wire", "28.00")
    with b.engine.connect() as conn:
        preview = preview_sales_order(b.ctx(conn), CreateSalesOrder(
            customer="Initech", items=[{"item": "Copper Wire", "quantity": 4}],
            delivery_date=date(2026, 11, 20)))
    assert ("Item", "4 x Copper Wire @ 28.00 = 112.00") in _lines(preview)
    assert ("Total", "112.00 USD") in _lines(preview)
    assert _filled(preview) == []
    _, out = b.run("create_sales_order", customer="Initech",
                   items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert out.status == "committed", out.text
    assert out.data["total"] == "112.00", out.data


def test_a_second_rate_on_one_list_and_item_replaces_the_first(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    with b.engine.connect() as conn:
        preview = price_lists_mod.preview_item_price(
            b.ctx(conn),
            price_lists_mod.SetItemPrice(price_list="Wholesale", item="Copper Wire", rate="26.00"))
    assert ("Rate", "26.00 USD") in _lines(preview)
    assert ("Was", "25.00 USD") in _lines(preview)
    assert _rate_figures(preview) == ["26.00"]
    _, out = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="26.00")
    assert out.status == "committed", out.text
    assert out.data["rate"] == "26.00", out.data
    with b.engine.connect() as conn:
        rows = conn.execute(select(t.item_price).where(
            t.item_price.c.company_id == b.company)).mappings().all()
        assert [r["rate"] for r in rows] == [D("26.00")]
    _, so = b.run("create_sales_order", customer="Hooli",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    assert so.data["total"] == "104.00", so.data


def test_names_match_without_regard_to_case_and_spacing(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, out = b.run("set_customer_price_list", customer="hooli", price_list="  wholesale ")
    assert out.status == "committed", out.text
    assert out.data == {"customer": "Hooli", "price_list": "Wholesale"}, out.data
    with b.engine.connect() as conn:
        assert conn.execute(select(t.price_list.c.name).where(
            t.price_list.c.company_id == b.company)).scalars().all() == ["Wholesale"]
