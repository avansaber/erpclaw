"""Every card that changes an invoice switches its pay link off and says so.

With a live link the card shows a "Pay link" line; after approval the link is
off. With no link the card is today's, digest included. A link that comes or
goes between the card and its approval makes the card stale.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import create_engine

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_sales import discounts as d
from tests.support.demo_books import seed_demo

from pay_link_standin import LINKS, SWITCH_CALLS, install_into, plant


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def _pay_link_rows(card):
    return [value for label, value in _rows(card) if label == "Pay link"]


def _words(number):
    return f"The Stripe pay link of {number} is switched off by this card."


def _invoice(eng, customer="Hooli", item="Copper Wire", quantity="1"):
    owner = _owner(eng)
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": customer, "items": [{"item": item, "quantity": quantity}]})
    return posted["data"]["number"]


def _second_books(other_database):
    """Demo books on the second database, identical to the engine fixture's."""
    eng = create_engine(other_database)
    try:
        seed_demo(eng)
        return eng
    except BaseException:
        eng.dispose()
        raise


# --- the discount card ---

def test_discount_card_shows_a_live_link_and_switches_it_off(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, url="https://buy.stripe.com/demo-1")
    owner = _owner(engine)
    card = door.act(engine, "apply_invoice_discount", {"invoice": number, "percent": 10}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert LINKS[number]["state"] == "off"
    assert SWITCH_CALLS == ["link-1"]


def test_discount_card_switches_an_unanswered_link_off_without_a_call(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, state="unknown", url="", link_id=None)
    owner = _owner(engine)
    card, _ = _play(engine, owner, "apply_invoice_discount", {"invoice": number, "percent": 10})
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    assert LINKS[number]["state"] == "off"
    assert SWITCH_CALLS == []


def test_discount_card_leaves_a_paid_link_alone(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, state="paid")
    owner = _owner(engine)
    card, _ = _play(engine, owner, "apply_invoice_discount", {"invoice": number, "percent": 10})
    assert _pay_link_rows(card) == [], _rows(card)
    assert LINKS[number]["state"] == "paid"
    assert SWITCH_CALLS == []


def test_discount_card_without_a_link_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        owner = _owner(engine)
        card = door.act(engine, "apply_invoice_discount", {"invoice": number, "percent": 10}, owner)
        other_card = door.act(other, "apply_invoice_discount", {"invoice": number, "percent": 10},
                              _owner(other))
        assert card["kind"] == "card" and other_card["kind"] == "card", (card, other_card)
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
    finally:
        other.dispose()


def test_discount_preview_token_takes_the_link_words(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    inp = d.ApplyInvoiceDiscount(invoice=number, percent=Decimal("10"))
    with engine.connect() as conn:
        plain = d.preview_discount(company_ctx(conn), inp).state_token
    plant(number)
    with engine.connect() as conn:
        linked = d.preview_discount(company_ctx(conn), inp).state_token
    assert plain != linked


def test_discount_card_goes_stale_when_the_link_goes(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number)
    owner = _owner(engine)
    card = door.act(engine, "apply_invoice_discount", {"invoice": number, "percent": 10}, owner)
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    del LINKS[number]  # the link goes before the approval
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert _pay_link_rows(fresh) == [], _rows(fresh)


def test_discount_card_goes_stale_when_a_link_comes(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    owner = _owner(engine)
    card = door.act(engine, "apply_invoice_discount", {"invoice": number, "percent": 10}, owner)
    assert _pay_link_rows(card) == [], _rows(card)
    plant(number)  # a link comes before the approval
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert _pay_link_rows(fresh) == [_words(number)], _rows(fresh)


# --- the write-off card ---

def test_writeoff_card_shows_a_live_link_and_switches_it_off(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, url="https://buy.stripe.com/demo-2")
    owner = _owner(engine)
    card = door.act(engine, "write_off_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert LINKS[number]["state"] == "off"
    assert SWITCH_CALLS == ["link-1"]


def test_writeoff_card_without_a_link_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        owner = _owner(engine)
        card = door.act(engine, "write_off_invoice", {"invoice": number}, owner)
        other_card = door.act(other, "write_off_invoice", {"invoice": number}, _owner(other))
        assert card["kind"] == "card" and other_card["kind"] == "card", (card, other_card)
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
    finally:
        other.dispose()


# --- the cancel card ---

def test_cancel_card_shows_a_live_link_and_switches_it_off(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, state="unknown", url="", link_id=None)
    owner = _owner(engine)
    card = door.act(engine, "cancel_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert LINKS[number]["state"] == "off"
    assert SWITCH_CALLS == []


def test_cancel_card_without_a_link_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        owner = _owner(engine)
        card = door.act(engine, "cancel_invoice", {"invoice": number}, owner)
        other_card = door.act(other, "cancel_invoice", {"invoice": number}, _owner(other))
        assert card["kind"] == "card" and other_card["kind"] == "card", (card, other_card)
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
    finally:
        other.dispose()


# --- the credit-note card ---

def test_credit_note_card_shows_a_live_link_and_switches_it_off(engine, monkeypatch):
    install_into(monkeypatch, engine)
    number = _invoice(engine)
    plant(number, url="https://buy.stripe.com/demo-3")
    owner = _owner(engine)
    card = door.act(engine, "create_credit_note", {"invoice": number, "everything": True}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [_words(number)], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert LINKS[number]["state"] == "off"
    assert SWITCH_CALLS == ["link-1"]


def test_credit_note_card_without_a_link_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        owner = _owner(engine)
        card = door.act(engine, "create_credit_note", {"invoice": number, "everything": True}, owner)
        other_card = door.act(other, "create_credit_note", {"invoice": number, "everything": True},
                              _owner(other))
        assert card["kind"] == "card" and other_card["kind"] == "card", (card, other_card)
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
    finally:
        other.dispose()


# --- the payment card ---

def test_payment_card_shows_each_live_link_and_switches_them_off(engine, monkeypatch):
    install_into(monkeypatch, engine)
    first = _invoice(engine)
    second = _invoice(engine)
    plant(first, url="https://buy.stripe.com/demo-4")
    plant(second, url="https://buy.stripe.com/demo-5")
    owner = _owner(engine)
    card = door.act(engine, "record_payment",
                    {"customer": "Hooli", "amount": "56.00", "oldest_first": True}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [_words(first), _words(second)], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert LINKS[first]["state"] == "off" and LINKS[second]["state"] == "off"


def test_payment_card_without_a_link_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoices
    other = _second_books(other_database)
    try:
        first = _invoice(engine)
        _invoice(engine)
        assert _invoice(other) == first
        _invoice(other)
        owner = _owner(engine)
        fields = {"customer": "Hooli", "amount": "56.00", "oldest_first": True}
        card = door.act(engine, "record_payment", dict(fields), owner)
        other_card = door.act(other, "record_payment", dict(fields), _owner(other))
        assert card["kind"] == "card" and other_card["kind"] == "card", (card, other_card)
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
    finally:
        other.dispose()
