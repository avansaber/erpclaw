"""Shared shop setup and posting scenarios through the books door."""
import json
from pathlib import Path
from functools import partial

from erpclaw_core import door
from erpclaw_core.plugins import is_enabled
from tests.support.outside_replay import write_reply

HOST = "shop.example"
DAY = "2026-11-15"
ORDERS = "/wp-json/wc/v3/orders"
SETUP = {"kind": "woocommerce", "customer": "Online Shop Customers", "clearing_account": "1250",
         "shipping_account": "4300",
         "tax_map": {"Tax": "Sales Tax 8%"}, "first_order_date": DAY}


def act(engine, action, **fields):
    return door.act(engine, action, fields, door.person(engine))


def approve(engine, card):
    assert card["kind"] == "card", card
    answer = door.approve(engine, card["card_id"], card["digest"], door.person(engine))
    assert answer["kind"] == "posted", answer
    return answer


def switch(engine):
    return approve(engine, act(engine, "switch_on_plugin", plugin="shop_link", host=HOST))


def prepare_accounts(engine, opening="20"):
    approve(engine, act(engine, "add_customer", name=SETUP["customer"]))
    for number, name, parent, role in [("1250", "Shop clearing", "1000", "provider_clearing"),
                                       ("4300", "Shipping income", "4000", None)]:
        approve(engine, act(engine, "add_account", number=number, name=name, parent=parent))
        if role:
            approve(engine, act(engine, "change_account", account=number, role=role))
    approve(engine, act(engine, "add_tax_rate", name="Sales Tax 8%", rate="8", start=DAY))
    approve(engine, act(engine, "add_item", name="Mug", code="MUG", price="10.00", unit="each",
                        kind="stock", valuation_method="fifo"))
    approve(engine, act(engine, "record_opening_stock", date=DAY, lines=[
        {"item": "Mug", "warehouse": "Main Warehouse", "quantity": opening, "rate": "4.00"}]))


def configure(engine, *, use_taxes=True, **stock):
    prepare_accounts(engine, **stock)
    approve(engine, act(engine, "set_up_shop", **(SETUP if use_taxes else SETUP | {"tax_map": {}})))


def recorded():
    return json.loads((Path(__file__).parent / "replies" / HOST / "orders.json").read_text())


def fetch(engine, root, orders, n=1):
    write_reply(root, HOST, "GET", ORDERS, orders, n=n)
    result = act(engine, "fetch_shop_orders")
    assert result["kind"] == "read", result
    return result["data"]


def fetch_refund(engine, root, identifier):
    reply = json.loads((Path(__file__).parent / "replies" / HOST / f"refund-{identifier}.json").read_text())
    write_reply(root, HOST, "GET", ORDERS + f"/71/refunds/{identifier}", reply)
    result = act(engine, "fetch_shop_orders")
    assert result["kind"] == "read", result
    assert result["data"]["staged"] == 1


def scenario(request, engine, action):
    mp = request.getfixturevalue("monkeypatch")
    root = request.getfixturevalue("tmp_path")
    mp.setenv("ERPCLAW_TODAY", DAY)
    mp.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(root))
    with engine.connect() as conn:
        enabled = is_enabled(conn, "shop_link")
    if enabled:
        approve(engine, act(engine, "switch_off_plugin", plugin="shop_link"))
    switch(engine)
    prepare_accounts(engine)
    if action == "set_up_shop":
        return SETUP, ""
    approve(engine, act(engine, "set_up_shop", **SETUP))
    orders = recorded()
    if action == "post_shop_refunds":
        orders[0]["refunds"] = [{"id": 81}]
        orders[0].update(total="20.52", shipping_lines=[], coupon_lines=[], discount_total="0.00")
        orders[0]["line_items"][0]["total"] = "19.00"
    fetch(engine, root, orders)
    if action == "close_shop_row":
        return {"kind": "order", "shop_id": "71"}, ""
    if action == "post_shop_orders":
        return {"shop_id": "71"}, ""
    fetch_refund(engine, root, 81)
    approve(engine, act(engine, "post_shop_orders"))
    return {"shop_id": "81"}, ""


MONEY_SCENARIOS = {action: partial(scenario, action=action)
                   for action in ("post_shop_orders", "post_shop_refunds")}
NO_MONEY_SCENARIOS = {action: partial(scenario, action=action) for action in ("set_up_shop", "close_shop_row")}
NO_MONEY_UPDATES = {"close_shop_row": {"shop_staged_order": ("state",)}}
