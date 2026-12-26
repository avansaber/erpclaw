"""When goods left the stock a landed cost valued after it: the undo takes its money back from where it is now.

While no issue drew on the pool its share went into after it (under moving average any issue of the item in the
warehouse, under FIFO a take from the cost group it valued), the undo is the exact mirror. After such an issue, what
the pool still holds of the freight comes out of stock there, and what left with the issue comes out of cost of
goods; the stock is then worth what it would be worth without the freight.
"""
from __future__ import annotations

import pytest

from landed_cost_books import (check_ok, company, head_of, play, propose, receive_gr, record_bill, sell,
                               setup_books)
from landed_cost_reversal_books import BACK, spread

WIDGET = ("Widget", "Main Warehouse")


def _two_receipts(engine, cid, method, second_rate):
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": second_rate}])
    record_bill(engine, cid, [{"account": "6010", "amount": "20.00"}])
    play(engine, cid, {"receipts": ["GR-2026-00002"], "charge": "20.00", "bill": "BILL-2026-00001"})


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_units_sold_since_come_back_from_cost_of_goods(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    sell(engine, cid, "Widget", "2", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("4", "72.00")
    card = propose(engine, cid, BACK, "reverse_landed_cost")
    assert dict(card.card["lines"])["Back to freight"] == (
        "60.00 USD: 24.00 from Main Warehouse, 36.00 from cost of goods")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, *WIDGET) == ("4", "48.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_stock_that_left_the_pool_gives_its_part_back_from_cost_of_goods(engine, method):
    cid = company(engine)
    _two_receipts(engine, cid, method, "10.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "220.00")
    sell(engine, cid, "Widget", "10", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("10", "110.00")
    card = propose(engine, cid, BACK, "reverse_landed_cost")
    assert dict(card.card["lines"])["Back to freight"] == (
        "20.00 USD: 10.00 from Main Warehouse, 10.00 from cost of goods")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, *WIDGET) == ("10", "100.00")
    check_ok(engine, cid)


def test_fifo_takes_from_another_group_do_not_refuse(engine):
    cid = company(engine)
    _two_receipts(engine, cid, "fifo", "11.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "230.00")
    sell(engine, cid, "Widget", "10", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("10", "130.00")
    out = play(engine, cid, BACK, "reverse_landed_cost")[1]
    assert out.status == "committed"
    assert head_of(engine, cid, *WIDGET) == ("10", "110.00")
    check_ok(engine, cid)


def test_moving_average_any_issue_since_takes_its_part(engine):
    cid = company(engine)
    _two_receipts(engine, cid, "moving_average", "11.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "230.00")
    sell(engine, cid, "Widget", "10", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("10", "115.00")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, *WIDGET) == ("10", "105.00")  # without the freight: 210.00 for 20, 10 sold
    check_ok(engine, cid)
