"""The receive card's still-missing warning and its Received row: a rejected unit has arrived,
so only the units that never came are still missing."""
from __future__ import annotations

import pytest

from buying import (BOARD, TODAY, WAREHOUSE, WIRE, create_order, on_hand, order_status, receive,
                    receive_card, rows, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _missing(card):
    return [w for w in card["warnings"] if "still missing" in w]


def test_eight_arrived_one_broken_warns_two_missing(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = receive_card(eng, owner, number, [
        {"item": BOARD, "received": "8", "rejected": "1", "reason": "broken"}])
    assert _missing(card) == ["2 of Circuit Board still missing"]
    found = rows(card)
    assert found["Warehouse"]["value"] == WAREHOUSE
    assert found[BOARD]["amounts"] == ["30.00", "210.00"]
    assert found[f"Rejected {BOARD}"]["amounts"] == ["30.00"]
    assert found["Total"]["amounts"] == ["210.00"]
    assert found["Received"]["value"] == "7 of 10 received, 1 rejected, 2 still missing"
    assert {p["field"]: p["value"] for p in card["filled_in"]} == {
        "date": TODAY, "warehouse": WAREHOUSE}
    from erpclaw_core import door

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["status"] == "partly_received"
    assert order_status(eng, number) == "partly_received"
    assert on_hand(eng, owner, BOARD) == "47"


def test_every_unit_arrived_some_rejected_warns_nothing_missing(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = receive_card(eng, owner, number, [
        {"item": BOARD, "received": "10", "rejected": "2", "reason": "2 cracked"}])
    assert _missing(card) == []
    assert rows(card)["Received"]["value"] == "8 of 10 received, 2 rejected"


def test_earlier_rejected_units_count_as_arrived(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    receive(eng, owner, number, [
        {"item": BOARD, "received": "8", "rejected": "1", "reason": "broken"}])
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "1"}])
    assert _missing(card) == ["1 of Circuit Board still missing"]
    assert rows(card)["Received"]["value"] == "8 of 10 received, 1 rejected, 1 still missing"


def test_a_delivery_without_rejects_keeps_the_plain_row(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "6"}])
    assert _missing(card) == ["4 of Circuit Board still missing"]
    assert rows(card)["Received"]["value"] == "6 of 10 received, 4 still missing"


def test_each_line_warns_on_its_own_gap(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "6", "rate": "30.00"},
        {"item": WIRE, "quantity": "4", "rate": "28.00"}])
    card = receive_card(eng, owner, number, [
        {"item": BOARD, "received": "6", "rejected": "2", "reason": "bent"},
        {"item": WIRE, "received": "3", "rejected": "1", "reason": "cut short"}])
    assert _missing(card) == ["1 of Copper Wire still missing"]
    assert rows(card)["Received"]["value"] == "6 of 10 received, 3 rejected, 1 still missing"
