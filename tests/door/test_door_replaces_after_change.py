"""A card that follows "Change something" says that it replaces the old card.

An answer "Change something" on the page is a decline with a note. It ends
the card, so the next card of the same conversation finds no waiting card.
That next card still says `replaces` true, exactly once. A plain decline
with no note does not set it, and another conversation never sees it.
"""
from __future__ import annotations

import uuid

from erpclaw_core import approvals, door


INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
INVOICE_THREE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "3"}]}


def _owner(engine):
    return door.person(engine)


def _change(engine, card_id, owner, note="actually make it 3"):
    """A decline with a note, as the page sends it: the card ends."""
    return approvals.decline(engine, card_id, owner,
                             ownership_check=lambda _id: True, note=note)


def test_change_then_new_card_replaces_and_old_card_stays_ended(engine):
    owner = _owner(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=conversation)
    assert first["kind"] == "card"
    declined = _change(engine, first["card_id"], owner)
    assert declined.status == "declined"
    refused = door.approve(engine, first["card_id"], first["digest"], owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "declined")
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=conversation)
    assert second["kind"] == "card"
    assert second["replaces"] is True


def test_replaces_after_change_holds_exactly_once(engine):
    owner = _owner(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=conversation)
    assert first["kind"] == "card"
    assert _change(engine, first["card_id"], owner).status == "declined"
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=conversation)
    assert second["kind"] == "card" and second["replaces"] is True
    plain = door.decline(engine, second["card_id"], owner)
    assert plain["kind"] == "declined"
    third = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                     conversation_id=conversation)
    assert third["kind"] == "card"
    assert third["replaces"] is False


def test_plain_decline_sets_no_replaces(engine):
    owner = _owner(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=conversation)
    assert first["kind"] == "card"
    plain = door.decline(engine, first["card_id"], owner)
    assert plain["kind"] == "declined"
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=conversation)
    assert second["kind"] == "card"
    assert second["replaces"] is False


def test_other_conversation_sees_no_replaces(engine):
    owner = _owner(engine)
    first_conv, other_conv = str(uuid.uuid4()), str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=first_conv)
    assert first["kind"] == "card"
    assert _change(engine, first["card_id"], owner).status == "declined"
    other = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=other_conv)
    assert other["kind"] == "card"
    assert other["replaces"] is False
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=first_conv)
    assert second["kind"] == "card"
    assert second["replaces"] is True
