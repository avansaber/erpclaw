"""The shipping address moves no money: its scenario, as the shared money
check reads it, is drafted and approved through the real card path, shows
no books amounts and leaves every money table unchanged."""
from __future__ import annotations

from test_moves_money import _scenarios, approve_leaves_money

from erpclaw_sales.ship_to import SHIP_TO_CONTRACT


def test_setting_a_shipping_address_leaves_the_money_unchanged(request, engine):
    args, words = _scenarios()["set_ship_to_address"](request, engine)
    assert args["customer"] == "Hooli" and args["address_line1"] == "9 Warehouse Avenue"
    approve_leaves_money(engine, SHIP_TO_CONTRACT, args, words)
