"""Books for the shipping address and order file tests: approved cards
through the door, held uploads, and orders with deliveries on demo books."""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx


def play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def owner(eng):
    return door.person(eng)


def make_order(eng, holder, customer="Hooli", item="Motor Housing Unit", quantity="2",
               delivery_date="2026-11-20"):
    """A sales order for a service item, which delivers with no stock setup."""
    _, posted = play(eng, holder, "create_sales_order",
                     {"customer": customer, "items": [{"item": item, "quantity": quantity}],
                      "delivery_date": delivery_date})
    return posted["data"]["number"]


def make_delivery(eng, holder, number):
    """Deliver all that is left on the order; returns the delivery number."""
    _, posted = play(eng, holder, "deliver_order", {"order": number})
    return posted["data"]["number"]


def rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]
