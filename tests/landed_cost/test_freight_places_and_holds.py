"""A freight gives its cents to the places of a delivery in a fixed order: the place that received the goods,
then the others in the order their entries were written. A delivery cannot be undone while a live freight names
it, even when that freight put nothing in stock.
"""
from __future__ import annotations

import pytest

from landed_cost_books import (check_ok, company, extra_stock_account, head_of, landed_posting, make_warehouse, play,
                               propose, receive_gr, record_bill, sell, setup_books)
from landed_cost_reversal_books import balance

BILL1 = "BILL-2026-00001"
GR1, GR5 = "GR-2026-00001", "GR-2026-00005"


def _refused(engine, cid, args: dict, contract: str):
    from erpclaw_core.common import Refusal

    with pytest.raises(Refusal) as caught:
        card = propose(engine, cid, args, contract)
        assert card.status != "card", card.text
    return caught.value


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_the_places_of_a_delivery_come_in_the_order_they_were_written(engine, method):
    # Four earlier deliveries make a long row of entries in Far Store. Of 2 Widget into Main, 1 goes to Far, then
    # 1 to Second Store. The one cent of freight goes to Far, the place written first, on its own stock account.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_warehouse(engine, cid, "Second Store")
    make_warehouse(engine, cid, "Far Store", extra_stock_account(engine, cid, "1310", "Far Stock"))
    for _ in range(4):
        receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "3.00"}], warehouse="Far Store")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "1.00"}])
    for target in ("Far Store", "Second Store"):
        play(engine, cid, {"source": "Main Warehouse", "target": target,
                           "lines": [{"item": "Widget", "quantity": "1"}]}, "move_stock")
    record_bill(engine, cid, [{"account": "6010", "amount": "0.01"}])
    args = {"receipts": [GR5], "charge": "0.01", "bill": BILL1}

    card = propose(engine, cid, args)

    assert card.status == "card", card.text
    places = [(name, value) for name, value in card.card["lines"] if name in ("Second Store", "Far Store")]
    assert places == [("Far Store", "1: 0.01"), ("Second Store", "1: 0.00")]
    play(engine, cid, args)
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1310", "debit", "0.01"), ("6010", "credit", "0.01")]
    assert balance(engine, cid, "1310") == "13.01"
    assert head_of(engine, cid, "Widget", "Second Store") == ("1", "1.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_delivery_cannot_be_undone_while_a_freight_that_went_to_cost_of_goods_names_it(engine, method):
    # The one Widget is sold, so the freight goes all to cost of goods. With the sale cancelled, the delivery is the
    # latest movement again, but the freight still names it.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "2.00"}])
    invoice = sell(engine, cid, "Widget", "1", "9.00")[1].data["number"]
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    out = play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})[1]
    assert out.text.endswith("0.00 USD to stock, 10.00 USD to cost of goods."), out.text
    play(engine, cid, {"invoice": invoice}, "cancel_invoice")

    refused = _refused(engine, cid, {"delivery": GR1}, "reverse_goods_received")

    assert refused.code == "not_latest"
    assert str(refused) == "LC-2026-00001 added freight to these goods after this document. Undo LC-2026-00001 first."
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("1", "2.00")
    play(engine, cid, {"landed_cost": "LC-2026-00001"}, "reverse_landed_cost")
    play(engine, cid, {"delivery": GR1}, "reverse_goods_received")  # free after the undo of the freight
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("0", "0.00")
    assert balance(engine, cid, "5100") == "0.00"
    check_ok(engine, cid)
