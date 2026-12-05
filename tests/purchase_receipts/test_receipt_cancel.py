"""Cancel an untouched receipt: the mirror, the status back, stock back, receive again."""
from __future__ import annotations

import pytest

from buying import (BOARD, TODAY, create_order, on_hand, order_status, receive, receive_card,
                    cancel, cancel_card, rows, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_cancel_mirrors_and_returns_the_order(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "6", "rate": "30.00"}])
    _, made = receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    receipt = made["data"]["number"]
    assert on_hand(eng, owner, BOARD) == "46"
    card = cancel_card(eng, owner, receipt)
    found = rows(card)
    assert found[BOARD]["amounts"] == ["180.00"]
    assert found["Total"]["amounts"] == ["180.00"]
    assert {p["field"]: p["value"] for p in card["filled_in"]} == {"date": TODAY}
    from erpclaw_core import door

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": receipt}
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "credit",
         "amount": "180.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "debit",
         "amount": "180.00", "party": None}]
    assert order_status(eng, number) == "submitted"
    assert on_hand(eng, owner, BOARD) == "40"
    again, posted_again = receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    assert posted_again["data"]["number"] == "PRN-2026-00002"
    assert posted_again["data"]["status"] == "received"
    assert on_hand(eng, owner, BOARD) == "46"


def test_cancel_twice_refuses(books):
    from erpclaw_core import door

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "6", "rate": "30.00"}])
    _, made = receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    receipt = made["data"]["number"]
    cancel(eng, owner, receipt)
    refused = door.act(eng, "cancel_purchase_receipt", {"receipt": receipt}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "already_cancelled"
