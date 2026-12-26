"""The figures on the cards that post shop orders and shop refunds: each row's text and its amounts, in order."""
from test_shop_orders import shop, shop_off_in_demo_books  # noqa: F401
from tests.card_figures import row_figures
from tests.shop_link.scenarios import act, approve, fetch, fetch_refund, recorded


def _rows(engine, card, label):
    assert card["kind"] == "card", card
    return row_figures(engine, card["card_id"], label)


def test_the_order_card_gives_the_invoice_rows_and_the_payment_their_figures(shop, tmp_path):  # noqa: F811
    fetch(shop, tmp_path, recorded())
    card = act(shop, "post_shop_orders")
    assert _rows(shop, card, "71") == [("23.76", ["23.76"])]
    assert _rows(shop, card, "Tax") == [("Sales Tax 8% on 22.00 = 1.76", ["22.00", "1.76"])]
    assert _rows(shop, card, "Total") == [("23.76 USD", ["23.76"])]
    assert _rows(shop, card, "Payment into clearing") == [("23.76", ["23.76"])]


def test_the_refund_card_gives_the_credit_rows_their_figures(shop, tmp_path):  # noqa: F811
    order, = recorded()
    order.update(total="20.52", shipping_total="0.00", shipping_lines=[], coupon_lines=[], discount_total="0.00",
                 refunds=[{"id": 81}])
    order["line_items"][0]["total"] = "19.00"
    fetch(shop, tmp_path, [order])
    fetch_refund(shop, tmp_path, 81)
    approve(shop, act(shop, "post_shop_orders"))
    card = act(shop, "post_shop_refunds", shop_id="81")
    assert _rows(shop, card, "Untaxed") == [("9.50 USD", ["9.50"])]
    assert _rows(shop, card, "Tax") == [("Sales Tax 8% on 9.50 = 0.76", ["9.50", "0.76"])]
    assert _rows(shop, card, "Total credit") == [("10.26 USD", ["10.26"])]
