"""door.decline takes an optional note and passes it on.

With a note, the conversation's next card says `replaces` true, once.
Without a note (omitted or None), it behaves as today: no replaces.
"""
from __future__ import annotations

import uuid

from erpclaw_core import door


INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
INVOICE_THREE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "3"}]}


def test_door_decline_with_note_sets_replaces_once(engine):
    owner = door.person(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=conversation)
    assert first["kind"] == "card"
    declined = door.decline(engine, first["card_id"], owner, "actually make it 3")
    assert declined["kind"] == "declined"
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=conversation)
    assert second["kind"] == "card"
    assert second["replaces"] is True
    plain = door.decline(engine, second["card_id"], owner)
    assert plain["kind"] == "declined"
    third = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                     conversation_id=conversation)
    assert third["kind"] == "card"
    assert third["replaces"] is False


def test_door_decline_without_note_behaves_as_today(engine):
    owner = door.person(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner,
                     conversation_id=conversation)
    assert first["kind"] == "card"
    declined = door.decline(engine, first["card_id"], owner, None)
    assert declined == {"kind": "declined", "card_id": first["card_id"],
                        "action": "create_invoice",
                        "text": "Not saved. Nothing changed in your books."}
    second = door.act(engine, "create_invoice", dict(INVOICE_THREE), owner,
                      conversation_id=conversation)
    assert second["kind"] == "card"
    assert second["replaces"] is False
