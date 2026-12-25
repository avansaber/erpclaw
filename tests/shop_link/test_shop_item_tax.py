"""A shop order line on which the shop charged no tax says "no tax" in its own field, so the tax of the item is not
asked for it. The card says that the shop charged none and what the item holds. A tax the shop names is still
the shop's.

The books hold a Sales Tax 8% (the shop's) and a VAT 20%; the Mug holds VAT 20%.
"""
from decimal import Decimal

from sqlalchemy import select

from erpclaw_sales import tables as sales
from tests.shop_link.scenarios import act, approve, fetch, recorded
from tests.shop_link.test_shop_orders import rows, shop, shop_off_in_demo_books  # noqa: F401 (the fixtures)


def card_rows(card):
    assert card["kind"] == "card", card
    return [(row["label"], row["value"]) for row in card["rows"]]


def an_order_without_tax():
    orders = recorded()
    orders[0]["line_items"][0]["taxes"] = []
    orders[0]["shipping_lines"][0]["taxes"] = []
    orders[0]["total"] = "22.00"
    return orders


def hold_vat(engine):
    approve(engine, act(engine, "add_tax_rate", name="VAT 20%", rate="20"))
    approve(engine, act(engine, "set_item_tax", items=["Mug"], taxes=[{"tax": "VAT 20%"}]))


def test_an_order_without_tax_for_an_item_that_holds_vat_posts_at_the_shops_total_and_says_so(shop, tmp_path):
    hold_vat(shop)
    fetch(shop, tmp_path, an_order_without_tax())

    card = act(shop, "post_shop_orders")
    shown = card_rows(card)
    assert ("Tax note", "The web shop charged none on Mug. The item holds VAT 20%.") in shown
    assert ("Tax note", "The web shop charged none on Shipping, and it has no tax of its own.") in shown
    assert ("No tax", "No tax on any line.") in shown
    posted = approve(shop, card)
    assert posted["data"]["posted"] == ["71"]
    with shop.connect() as conn:
        invoice = conn.execute(select(sales.invoice).where(
            sales.invoice.c.outside_order_id == "shop:71")).mappings().one()
    assert invoice["total"] == Decimal("22.00")
    assert rows(shop)[0]["state"] == "posted"


def test_a_tax_the_shop_names_stands_and_the_card_says_what_the_item_holds(shop, tmp_path):
    hold_vat(shop)
    fetch(shop, tmp_path, recorded())

    card = act(shop, "post_shop_orders")
    assert ("Tax note", "Sales Tax 8% on Mug, as named. Mug holds VAT 20%.") in card_rows(card)
    posted = approve(shop, card)
    assert posted["data"]["posted"] == ["71"]
    with shop.connect() as conn:
        invoice = conn.execute(select(sales.invoice).where(
            sales.invoice.c.outside_order_id == "shop:71")).mappings().one()
    assert invoice["total"] == Decimal("23.76")
