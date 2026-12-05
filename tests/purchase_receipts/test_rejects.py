"""Rejects on arrival: the rejected value posts nothing and stays out of stock."""
from __future__ import annotations

import pytest

from buying import (BOARD, SUPPLIER, WAREHOUSE, create_order, on_hand, order_status, receive,
                    rows, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_rejected_units_keep_their_value_out(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card, posted = receive(eng, owner, number, [
        {"item": BOARD, "received": "10", "rejected": "2", "reason": "2 cracked"}])
    found = rows(card)
    assert found[BOARD]["amounts"] == ["30.00", "240.00"]
    assert found[f"Rejected {BOARD}"]["amounts"] == ["60.00"]
    assert "2 cracked" in found[f"Rejected {BOARD}"]["value"]
    assert found["Total"]["amounts"] == ["240.00"]
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit",
         "amount": "240.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "credit",
         "amount": "240.00", "party": None}]
    assert posted["data"]["status"] == "partly_received"
    assert order_status(eng, number) == "partly_received"
    assert on_hand(eng, owner, BOARD) == "48"
