"""A second landed cost counts no unit on hand that an earlier receipt line already holds.

Two receipts of one item in one warehouse, most of it sold: the stock entries
are read again unit by unit, and the sale took the oldest units first, so the
units still held belong to the newer receipt, whichever lines one card names.
A card over the older receipt alone finds nothing held there, and a card over
the newer receipt alone takes the units left. The two cards together send to
stock what one card over both receipts sends, in either order, under moving
average and under FIFO; the rest goes to cost of goods.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from landed_cost_books import (check_ok, company, figures, head_of, landed_posting, play, propose,
                               record_bill, receive_gr, sell, setup_books)

OLDER, NEWER = "GR-2026-00001", "GR-2026-00002"
# One card of 20.00 over both receipts, by value: 5.00 to stock, 15.00 to cost of goods.
WHOLE_TO_STOCK, WHOLE_STAYS, WHOLE_HEAD = "5.00", "15.00", ("5", "55.00")
# Each receipt's own card of 10.00: received, on hand, share, to stock, to cost of goods.
OWN_CARD = {OLDER: ["10", "0", "10.00", "0.00", "10.00"],
            NEWER: ["10", "5", "10.00", "5.00", "5.00"]}
POSTED = {OLDER: [("5100", "debit", "10.00"), ("6010", "credit", "10.00")],
          NEWER: [("1300", "debit", "5.00"), ("5100", "debit", "5.00"), ("6010", "credit", "10.00")]}


def two_receipts_most_sold(engine, method: str) -> str:
    """Two receipts of 10 Widgets at 10.00, then 15 sold: 5 on hand worth 50.00."""
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    sell(engine, cid, "Widget", "15", "20.00")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("5", "50.00")
    return cid


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_one_card_over_both_receipts(engine, method):
    cid = two_receipts_most_sold(engine, method)
    record_bill(engine, cid, [{"account": "6010", "amount": "20.00"}])
    args = {"receipts": [OLDER, NEWER], "charge": "20.00", "bill": "BILL-2026-00001"}
    card = propose(engine, cid, args)
    assert card.status == "card", card.text
    assert figures(card, "To stock") == [WHOLE_TO_STOCK]
    assert figures(card, "To cost of goods") == [WHOLE_STAYS]
    play(engine, cid, args)
    assert head_of(engine, cid, "Widget", "Main Warehouse") == WHOLE_HEAD
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
@pytest.mark.parametrize("order", [[OLDER, NEWER], [NEWER, OLDER]], ids=["older_first", "newer_first"])
def test_a_card_for_each_receipt_counts_each_unit_once(engine, method, order):
    cid = two_receipts_most_sold(engine, method)
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    to_stock, stays = [], []
    for number, (receipt, bill) in enumerate(zip(order, ["BILL-2026-00001", "BILL-2026-00002"]), 1):
        args = {"receipts": [receipt], "charge": "10.00", "bill": bill, "split": "by_value"}
        card = propose(engine, cid, args)
        assert card.status == "card", card.text
        assert figures(card, f"Widget ({receipt} line 1)") == OWN_CARD[receipt], receipt
        to_stock += figures(card, "To stock")
        stays += figures(card, "To cost of goods")
        out = play(engine, cid, args)[1]
        voucher = f"LC-2026-{number:05d}"
        assert out.data["number"] == voucher
        assert landed_posting(engine, cid, voucher) == POSTED[receipt], receipt
    assert dict(zip(order, to_stock)) == {OLDER: "0.00", NEWER: "5.00"}
    assert dict(zip(order, stays)) == {OLDER: "10.00", NEWER: "5.00"}
    assert sum(map(Decimal, to_stock)) == Decimal(WHOLE_TO_STOCK)
    assert sum(map(Decimal, stays)) == Decimal(WHOLE_STAYS)
    assert head_of(engine, cid, "Widget", "Main Warehouse") == WHOLE_HEAD
    check_ok(engine, cid)
