"""Two receipts on one order: postings, statuses, warning and filled-in pairs."""
from __future__ import annotations

import pytest

from buying import (BOARD, DELIVERY, SUPPLIER, TODAY, WAREHOUSE, create_order, on_hand,
                    order_status, receive, receive_card, rows, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_first_receipt_posts_and_warns(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    assert number == "PO-2026-00001"
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "6"}])
    assert card["title"] == "Receive goods against an order"
    found = rows(card)
    assert found[BOARD]["amounts"] == ["30.00", "180.00"]
    assert found["Total"]["amounts"] == ["180.00"]
    assert sorted(b["amount"] for b in card["books"] if b["amount"]) == ["180.00", "180.00"]
    assert {p["field"]: p["value"] for p in card["filled_in"]} == {
        "date": TODAY, "warehouse": WAREHOUSE}
    assert any("4 of Circuit Board still missing" in w for w in card["warnings"])
    from erpclaw_core import door

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "PRN-2026-00001", "order": number,
                              "status": "partly_received"}
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit",
         "amount": "180.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "credit",
         "amount": "180.00", "party": None}]
    assert order_status(eng, number) == "partly_received"
    assert on_hand(eng, owner, BOARD) == "46"


def test_second_receipt_completes_the_order(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    card, posted = receive(eng, owner, number, [{"item": BOARD, "received": "4"}])
    found = rows(card)
    assert found[BOARD]["amounts"] == ["30.00", "120.00"]
    assert found["Total"]["amounts"] == ["120.00"]
    assert card["warnings"] == []
    assert posted["data"] == {"number": "PRN-2026-00002", "order": number,
                              "status": "received"}
    assert order_status(eng, number) == "received"
    assert on_hand(eng, owner, BOARD) == "50"
