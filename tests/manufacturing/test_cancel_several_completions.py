"""The cancel of a work order completed in more than one part: every completion is reversed, newest first, each
checked against the stock as it stands once the newer ones are reversed, so the completions of the order itself never
stand in the way. A later movement of that stock outside the order still refuses the cancel, with stock's words, and
nothing moves. The figures are worked by hand from the receipts below."""
from __future__ import annotations

import pytest

from work_order_books import D, Shop  # tests/manufacturing is on the path


@pytest.fixture
def shop(engine):
    """100 Part-A at 1.00 (100.00) and 100 Part-B at 0.50 (50.00) in Main Warehouse; a Widget is 2 Part-A and 3
    Part-B, so one Widget costs 3.50."""
    s = Shop(engine, "Part-A", "Part-B", "Widget")
    s.received("Part-A", "100", "1.00")
    s.received("Part-B", "100", "0.50")
    s.bom("Widget", ("Part-A", "2"), ("Part-B", "3"))
    return s


def test_two_partial_completions_with_scrap_both_reverse(shop):
    """An order of 10 Widgets. The first completion takes 4 good and 1 scrapped: the components of all 5 are
    consumed (10 Part-A, 10.00, and 15 Part-B, 7.50) and the 4 good Widgets are received at 17.50. The second takes 3
    good (6 Part-A, 6.00, and 9 Part-B, 4.50) at 10.50. The cancel shows both, newest first, reverses 28.00, and its
    approval puts every figure back as before the first completion: Part-A 100 at 100.00, Part-B 100 at 50.00, no
    Widget, the inventory account at 150.00, two completion postings and two reversals."""
    inventory = shop.main_account()
    number = shop.released("Widget", "10")
    first = shop.play("complete_work_order", order=number, good="4", scrapped="1")
    assert first["data"]["value"] == "17.50"
    second = shop.play("complete_work_order", order=number, good="3")
    assert second["data"]["value"] == "10.50"
    assert shop.held("Widget") == ("7", D("28.00"))
    assert shop.held("Part-A") == ("84", D("84.00")) and shop.held("Part-B") == ("76", D("38.00"))

    card = shop.card("cancel_work_order", order=number)
    rows = shop.rows(card)
    labels = [label for label, _ in rows]
    assert labels.index("Completion 2") < labels.index("Completion 1")
    said = dict(rows)
    assert said["Completion 2"].startswith("3 each of Widget at 10.50 USD, dated ")
    assert said["Completion 1"].startswith("4 each of Widget at 17.50 USD, dated ")
    assert said["Value reversed"] == "28.00 USD"
    assert shop.needs(card)["amount"] == "28.00"
    out = shop.approve(card)
    assert (out["kind"], out["data"]["value"], out["data"]["reversed"]) == ("posted", "28.00", 2)

    assert shop.order_row(number)["status"] == "cancelled"
    assert shop.held("Part-A") == ("100", D("100.00")) and shop.held("Part-B") == ("100", D("50.00"))
    assert shop.held("Widget") == ("0", D("0"))
    assert shop.balance(inventory) == D("150.00")
    assert shop.postings("mfg_completion") == 2 and shop.postings("mfg_completion:reversal") == 2
    shop.verified()


def test_a_later_sale_of_the_finished_goods_still_refuses_the_cancel(shop):
    """An order of 10 Widgets completed in two parts, 2 and then 3 (7.00 and 10.50); one Widget is then delivered on
    a sales order, a movement of that stock outside the order. The cancel is refused with stock's not-latest words,
    and nothing moves: no entry, the order still released, 4 Widgets held."""
    number = shop.released("Widget", "10")
    assert shop.play("complete_work_order", order=number, good="2")["data"]["value"] == "7.00"
    assert shop.play("complete_work_order", order=number, good="3")["data"]["value"] == "10.50"
    sale = shop.play("create_sales_order", customer="Acme Corporation", delivery_date="2026-12-31",
                     items=[{"item": "Widget", "quantity": "1"}])["data"]["number"]
    shop.play("deliver_order", order=sale)
    moved = shop.entries()

    refused = shop.refused("cancel_work_order", order=number)
    assert (refused["code"], refused["text"]) == (
        "not_latest", "Stock has moved since this document, so it cannot be reversed.")
    assert shop.entries() == moved and shop.order_row(number)["status"] == "released"
    assert shop.held("Widget") == ("4", D("14.00"))
    shop.verified()
