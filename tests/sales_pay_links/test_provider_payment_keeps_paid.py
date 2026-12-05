"""A payment that the payments plugin posts leaves its paid link paid.

The provider's payment reaches the books through the sales customer-payment
service; the switch-off it triggers leaves a paid link as it is.
"""
from __future__ import annotations

from erpclaw_core import door

from pay_link_standin import LINKS, SWITCH_CALLS, install_caller, plant


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def test_provider_payment_leaves_its_paid_link_paid(engine, monkeypatch):
    install_caller(monkeypatch, engine)
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_invoice",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    plant(number, state="paid", url="https://buy.stripe.com/demo-paid")
    _, posted = _play(engine, owner, "pay_invoice_through_provider", {"invoice": number})
    assert posted["data"]["payment"].startswith("PAY-"), posted
    assert LINKS[number]["state"] == "paid"
    assert SWITCH_CALLS == []
