"""The list of shop rows is a short one."""
from decimal import Decimal

from tests.shop_link.scenarios import act, fetch, recorded
from tests.shop_link.test_shop_orders import plain_order, rows, shop, shop_off_in_demo_books  # noqa: F401


def test_the_list_shows_the_latest_fifty_rows(shop, tmp_path):
    older = plain_order(101) | {"date_created_gmt": "2026-11-14T11:59:00"}
    assert fetch(shop, tmp_path, [older, *(plain_order(number) for number in range(102, 152))])["staged"] == 51
    assert sorted(row["shop_id"] for row in rows(shop)) == [str(number) for number in range(102, 152)]


def test_the_list_shows_the_goods_and_the_postage_of_an_order(shop, tmp_path):
    order, = recorded()
    fetch(shop, tmp_path, [order])
    answer = act(shop, "list_shop_orders")
    line = answer["text"].splitlines()[-1]
    row, = answer["data"]["rows"]
    assert " Goods: " in line and " Postage " in line, line
    assert row["goods"] and row["goods"][0]["sku"] in line
    assert row["postage"] == format(sum(Decimal(s["total"]) for s in order["shipping_lines"]), "f")
    assert [a["what"] for a in answer["amounts"]] == ["postage"]


def test_a_held_order_names_the_tax_name_to_set(shop, tmp_path):
    order = plain_order(71)
    for line in order["tax_lines"]:
        line["label"] = "Mystery Tax"
    fetch(shop, tmp_path, [order])
    card = act(shop, "post_shop_orders")
    held = [row["value"] for row in card["rows"] if row["label"] == "71"]
    assert held and "'Mystery Tax'" in held[0] and "Set it with set_up_shop" in held[0], card


def test_the_postage_of_an_order_in_another_currency_is_in_its_currency(shop, tmp_path):
    order = plain_order(72) | {"currency": "EUR"}
    fetch(shop, tmp_path, [order])
    answer = act(shop, "list_shop_orders")
    row, = answer["data"]["rows"]
    assert row["currency"] == "EUR", row
    assert [(a["what"], a["currency"]) for a in answer["amounts"]] == [("postage", "EUR")], answer["amounts"]


def test_a_card_on_which_every_order_is_held_says_that_nothing_posts(shop, tmp_path):
    order = plain_order(73)
    for line in order["tax_lines"]:
        line["label"] = "Mystery Tax"
    fetch(shop, tmp_path, [order])
    card = act(shop, "post_shop_orders")
    shown = {row["label"]: row["value"] for row in card["rows"]}
    assert shown["Nothing posts"] == "Nothing posts. This records why an order waits.", card["rows"]
    assert "Total to post" not in shown and "73" in shown, card["rows"]
