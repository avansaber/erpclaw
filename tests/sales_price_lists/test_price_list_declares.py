"""The price list contracts as registered: their names, places, amounts, and money declarations."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins

from erpclaw_sales import price_lists as price_lists_mod

load_plugins()


def test_contracts_and_places():
    assert [c.name for c in price_lists_mod.CONTRACTS] == [
        "set_item_price", "set_customer_price_list", "list_item_prices"]
    assert REGISTRY.contracts["set_item_price"] is price_lists_mod.SET_ITEM_PRICE
    assert REGISTRY.contracts["set_customer_price_list"] is price_lists_mod.SET_CUSTOMER_PRICE_LIST
    assert REGISTRY.contracts["list_item_prices"] is price_lists_mod.LIST_ITEM_PRICES
    places = price_lists_mod.DECLARES["tool_areas"]
    assert (places["set_item_price"].area, places["set_item_price"].place) == ("quotes_orders", 140)
    assert (places["set_customer_price_list"].area, places["set_customer_price_list"].place) == (
        "customers_items", 50)
    assert (places["list_item_prices"].area, places["list_item_prices"].place) == ("quotes_orders", 150)


def test_amounts_money_and_dates():
    assert price_lists_mod.SET_ITEM_PRICE.amounts == ()
    assert price_lists_mod.SET_ITEM_PRICE.moves_money is False
    assert price_lists_mod.SET_CUSTOMER_PRICE_LIST.amounts == ()
    assert price_lists_mod.SET_CUSTOMER_PRICE_LIST.moves_money is False
    assert price_lists_mod.LIST_ITEM_PRICES.amounts == ("rate",)
    assert price_lists_mod.SET_ITEM_PRICE.no_date_reason == {"en": "Setting a price list rate posts nothing."}
    assert price_lists_mod.SET_CUSTOMER_PRICE_LIST.no_date_reason == {
        "en": "Setting a customer's price list posts nothing."}
