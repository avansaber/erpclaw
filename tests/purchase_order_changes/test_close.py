"""The bulk close card: open values per order, skipped orders named, nothing posts."""
from __future__ import annotations

from datetime import date

import pytest

import order_change_helpers as h
from erpclaw_core import door

ELM = "Elm Bearing Foundry"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
HOUSING = "Motor Housing Unit"


@pytest.fixture
def books(monkeypatch):
    with h.fresh_books(monkeypatch) as books_:
        yield books_


@pytest.fixture
def shop(books):
    return h.make_shop(books)


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _close(eng, owner, orders):
    card = door.act(eng, "close_purchase_orders", {"orders": orders}, owner)
    assert card["kind"] == "card", card
    return card


def test_close_shows_open_values_and_skips_cancelled(books, shop):
    eng, owner = books
    part = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(part, WIRE, "2")
    shop.plant_bill(part, [(WIRE, "2", "18.00")])
    untouched = shop.mk_order(ELM, [{"item": HOUSING, "quantity": "1", "rate": "120.00"}])
    dropped = shop.mk_order(ELM, [{"item": BOARD, "quantity": "2", "rate": "30.00"}])
    card = door.act(eng, "cancel_purchase_order", {"order": dropped}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = _close(eng, owner, [part, untouched, dropped])
    assert card["title"] == "Close purchase orders"
    rows = _rows(card)
    assert rows[part]["amounts"] == ["36.00"]
    assert rows[untouched]["amounts"] == ["120.00"]
    assert rows[f"Skipped {dropped}"]["value"] == "cancelled"
    assert rows[f"Skipped {dropped}"]["amounts"] == []
    assert rows["Total closed"]["amounts"] == ["156.00"]
    assert card["books"] == [{"text": "Nothing posts.", "amount": None}]
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"total": "156.00"}
    assert posted["ledger"] == []
    assert posted["text"] == ("Closed 2 purchase orders: total closed 156.00. "
                              f"Skipped {dropped} (cancelled).")
    for number in (part, untouched):
        order = shop.order_row(number)
        assert order["status"] == "closed" and order["closed_at"] == date(2026, 11, 15)
    assert shop.order_row(dropped)["status"] == "cancelled"


def test_close_again_refuses_nothing_to_close(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = _close(eng, owner, [number])
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"total": "72.00"}
    out = door.act(eng, "close_purchase_orders", {"orders": [number]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "nothing_to_close"
    assert number in out["text"]
    assert out["choices"] == []


def test_close_closes_an_automatically_closed_order_too(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "2", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "2")
    shop.plant_bill(number, [(WIRE, "2", "18.00")])
    assert shop.refresh_status(number) == "closed"
    assert shop.order_row(number)["closed_at"] is None
    card = _close(eng, owner, [number])
    rows = _rows(card)
    assert rows[number]["amounts"] == ["0.00"]
    assert rows["Total closed"]["amounts"] == ["0.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"total": "0.00"}
    order = shop.order_row(number)
    assert order["status"] == "closed" and order["closed_at"] == date(2026, 11, 15)


def test_close_adds_credited_back_to_open(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "4")
    bill = shop.plant_bill(number, [(WIRE, "4", "18.00")])
    shop.plant_credit(bill, [(1, "1")])
    card = _close(eng, owner, [number])
    assert _rows(card)[number]["amounts"] == ["18.00"]
    assert _rows(card)["Total closed"]["amounts"] == ["18.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"total": "18.00"}


def test_close_unknown_empty_and_repeated(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    out = door.act(eng, "close_purchase_orders", {"orders": ["PO-2026-00099"]}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_unknown")
    out = door.act(eng, "close_purchase_orders", {"orders": []}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "invalid_field")
    card = _close(eng, owner, [number, number])
    assert _rows(card)[number]["amounts"] == ["72.00"]
    assert _rows(card)["Total closed"]["amounts"] == ["72.00"]
