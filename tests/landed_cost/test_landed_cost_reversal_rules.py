"""When a landed cost can no longer be reversed: the units it valued are gone, or the share moved.

A reversal takes back the stored on-hand share only while every unit it valued is still on hand and still
carries the share. Units sold from the receipt line refuse it. So does an issue that drew on the pool the
share went into, even while the newest-first count still shows the line full: under moving average any
issue of the item in the warehouse after the landed cost, under FIFO a take from the receipt's own group.
"""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal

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
def test_units_sold_since_refuse(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    sell(engine, cid, "Widget", "2", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("4", "72.00")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_units_gone", caught.value.message
    assert caught.value.message == (
        "GR-2026-00001 line 1 holds 4 on hand, fewer than the 6 LC-2026-00001 valued: the part sold since "
        "carried its share into cost of goods sold. LC-2026-00001 cannot be reversed.")
    assert head_of(engine, cid, *WIDGET) == ("4", "72.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_stock_that_left_the_pool_refuses(engine, method):
    cid = company(engine)
    _two_receipts(engine, cid, method, "10.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "220.00")
    sell(engine, cid, "Widget", "10", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("10", "110.00")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_stock_moved", caught.value.message
    assert caught.value.message == (
        "Widget in Main Warehouse was issued after LC-2026-00001 from the stock it valued, so part of its share "
        "is in cost of goods sold. LC-2026-00001 cannot be reversed.")
    assert head_of(engine, cid, *WIDGET) == ("10", "110.00")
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


def test_moving_average_any_issue_since_refuses(engine):
    cid = company(engine)
    _two_receipts(engine, cid, "moving_average", "11.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "230.00")
    sell(engine, cid, "Widget", "10", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("10", "115.00")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_stock_moved", caught.value.message
    check_ok(engine, cid)
