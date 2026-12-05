"""A two-line receipt posts one inventory line and one 2300 line."""
from __future__ import annotations

import pytest

from buying import (BOARD, SUPPLIER, WAREHOUSE, WIRE, create_order, order_status, receive,
                    rows, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_two_lines_share_one_posting_pair(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "6", "rate": "30.00"},
        {"item": WIRE, "quantity": "4", "rate": "28.00"}])
    card, posted = receive(eng, owner, number, [
        {"item": BOARD, "received": "6"}, {"item": WIRE, "received": "2"}])
    found = rows(card)
    assert found[BOARD]["amounts"] == ["30.00", "180.00"]
    assert found[WIRE]["amounts"] == ["28.00", "56.00"]
    assert found["Total"]["amounts"] == ["236.00"]
    assert any("2 of Copper Wire still missing" in w for w in card["warnings"])
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit",
         "amount": "236.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "credit",
         "amount": "236.00", "party": None}]
    assert posted["data"]["status"] == "partly_received"
    assert order_status(eng, number) == "partly_received"
