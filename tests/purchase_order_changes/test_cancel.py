"""The purchase order cancel card: untouched orders end, touched ones are turned away."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError

import order_change_helpers as h
from bookdiff import changes, snapshot
from erpclaw_core import door
from erpclaw_purchases import order_tables as ot

ELM = "Elm Bearing Foundry"
CITY = "City Power"
WIRE = "Copper Wire"


@pytest.fixture
def books(monkeypatch):
    with h.fresh_books(monkeypatch) as books_:
        yield books_


@pytest.fixture
def shop(books):
    return h.make_shop(books)


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def test_cancel_then_cancel_again(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    before = snapshot(eng)
    card = door.act(eng, "cancel_purchase_order", {"order": number}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Cancel a purchase order"
    rows = _rows(card)
    assert rows["Order"]["value"] == number
    assert rows["Supplier"]["value"] == ELM
    assert rows["Total"]["amounts"] == ["72.00"]
    assert rows["Date"]["value"] == "15 Nov 2026"
    assert card["books"] == [{"text": "Nothing posts.", "amount": None}]
    assert card["warnings"] == []
    assert [(p["field"], p["value"]) for p in card["filled_in"]] == [("date", "2026-11-15")]
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": number}
    assert posted["ledger"] == []
    assert posted["text"] == f"Cancelled purchase order {number} for {ELM}: 72.00."
    order = shop.order_row(number)
    assert order["status"] == "cancelled" and order["cancelled_at"] == date(2026, 11, 15)
    out = door.act(eng, "cancel_purchase_order", {"order": number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "already_cancelled"
    assert number in out["text"]
    assert out["choices"] == []


def test_cancel_of_a_sent_order_warns(books, shop):
    eng, owner = books
    number = shop.mk_order(CITY, [{"item": WIRE, "quantity": "2", "rate": "18.00"}])
    shop.set_sent(number)
    card = door.act(eng, "cancel_purchase_order", {"order": number}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Total"]["amounts"] == ["36.00"]
    assert card["warnings"] == ["The supplier was sent this order on 15 Nov 2026."]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": number}
    assert shop.order_row(number)["status"] == "cancelled"


def test_cancel_with_a_sent_date_keeps_it(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "cancel_purchase_order", {"order": number, "date": "2026-11-14"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Date"]["value"] == "14 Nov 2026"
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert shop.order_row(number)["cancelled_at"] == date(2026, 11, 14)


def test_cancel_of_a_touched_order_refuses(books, shop):
    eng, owner = books
    received = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(received, WIRE, "2")
    out = door.act(eng, "cancel_purchase_order", {"order": received}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "order_touched"
    assert out["text"] == f"{received} has receipts or bills; close it instead."
    assert out["next_action"] == "close_purchase_orders"
    assert out["choices"] == []
    billed = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_bill(billed, [(WIRE, "2", "18.00")])
    out = door.act(eng, "cancel_purchase_order", {"order": billed}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_touched")
    assert out["next_action"] == "close_purchase_orders"
    assert shop.order_row(received)["status"] == "submitted"
    assert shop.order_row(billed)["total"] == Decimal("72.00")


def test_cancel_of_a_closed_order_refuses(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "close_purchase_orders", {"orders": [number]}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "cancel_purchase_order", {"order": number}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_closed")
    assert number in out["text"]


@pytest.mark.postgres_only("roles and grants")
def test_order_trigger_freezes_cancelled_closed_and_set_dates(books, shop):
    eng, owner = books
    cancelled = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "cancel_purchase_order", {"order": cancelled}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with pytest.raises(DBAPIError, match="a cancelled order never changes again"):
        with eng.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.number == cancelled).values(total=Decimal("1.00")))
    closed = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "close_purchase_orders", {"orders": [closed]}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with pytest.raises(DBAPIError, match="an order with a close date never changes again"):
        with eng.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.number == closed).values(total=Decimal("1.00")))
    mailed = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.set_sent(mailed)
    with pytest.raises(DBAPIError, match="sent_at is set once"):
        shop.set_sent(mailed, "2026-11-16")
