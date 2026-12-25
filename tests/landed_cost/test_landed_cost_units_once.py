"""Each unit on hand counts once over the receipts of one landed cost.

Two receipts of one item in one warehouse, most of it sold: a sale takes the
oldest units first, so the units still on hand belong to the newest receipt,
up to what it received, and an older receipt holds only what is left. A
line's stock share is its share times its units on hand over what it
received; the rest goes to cost of goods. The figures are the same under
moving average and under FIFO.
"""
from __future__ import annotations

import pytest

from landed_cost_books import (check_ok, company, figures, head_of, landed_posting, play, propose,
                               record_bill, receive_gr, sell, setup_books)

TWO = ["GR-2026-00001", "GR-2026-00002"]


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_units_on_hand_go_to_the_newest_receipt_once(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    sell(engine, cid, "Widget", "15", "20.00")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("5", "50.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "20.00"}])
    args = {"receipts": TWO, "charge": "20.00", "bill": "BILL-2026-00001", "split": "by_value"}
    card = propose(engine, cid, args)
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "0", "10.00", "0.00", "10.00"]
    assert figures(card, "Widget (GR-2026-00002 line 1)") == ["10", "5", "10.00", "5.00", "5.00"]
    assert figures(card, "To stock") == ["5.00"]
    assert figures(card, "To cost of goods") == ["15.00"]
    out = play(engine, cid, args)[1]
    assert out.data["number"] == "LC-2026-00001"
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "5.00"), ("5100", "debit", "15.00"),
                                                            ("6010", "credit", "20.00")]
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("5", "55.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_the_newest_receipt_first_whatever_the_card_order(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    sell(engine, cid, "Widget", "12", "20.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "20.00"}])
    args = {"receipts": list(reversed(TWO)), "charge": "20.00", "bill": "BILL-2026-00001"}
    card = propose(engine, cid, args)
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00002 line 1)") == ["10", "8", "10.00", "8.00", "2.00"]
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "0", "10.00", "0.00", "10.00"]
    assert figures(card, "To stock") == ["8.00"]
    assert figures(card, "To cost of goods") == ["12.00"]
    play(engine, cid, args)
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("8", "88.00")
    check_ok(engine, cid)
