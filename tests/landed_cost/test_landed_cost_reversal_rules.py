"""When a landed cost can no longer be reversed: goods left the stock it valued after it.

A reversal is the exact mirror of the landed cost, so it runs only while its goods are still there: no issue
drew on the pool its share went into after it (under moving average any issue of the item in the warehouse,
under FIFO a take from the cost group it valued). The refusal names the document that took the goods, how
many, and says to cancel it first when that works now.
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
    invoice = sell(engine, cid, "Widget", "2", "20.00")[1].data["number"]
    assert head_of(engine, cid, *WIDGET) == ("4", "72.00")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_stock_moved", caught.value.message
    assert caught.value.message == (
        f"LC-2026-00001 can only be undone while its goods are still there. {invoice} took 2 of them after it. "
        f"Cancel {invoice} first.")
    assert head_of(engine, cid, *WIDGET) == ("4", "72.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_stock_that_left_the_pool_refuses(engine, method):
    cid = company(engine)
    _two_receipts(engine, cid, method, "10.00")
    assert head_of(engine, cid, *WIDGET) == ("20", "220.00")
    invoice = sell(engine, cid, "Widget", "10", "20.00")[1].data["number"]
    assert head_of(engine, cid, *WIDGET) == ("10", "110.00")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_stock_moved", caught.value.message
    assert caught.value.message == (
        f"LC-2026-00001 can only be undone while its goods are still there. {invoice} took 10 of them after it. "
        f"Cancel {invoice} first.")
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
