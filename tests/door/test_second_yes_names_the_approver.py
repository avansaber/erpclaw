"""A second Yes on a card that is approved already answers with the name of the person who approved it."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _people(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Priya", administration.ROLES["bookkeeper"], [cid])
        administration.add_principal(conn, "Lee", administration.ROLES["manager"], [cid])
    return door.person(engine), door.person(engine, "Priya"), door.person(engine, "Lee")


def _yes(engine, card, who):
    return door.approve(engine, card["card_id"], card["digest"], who)


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_second_yes_by_another_person_names_the_one_who_approved(engine):
    owner, priya, lee = _people(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), priya, "priya")
    assert card["kind"] == "card" and card["approvable"] is False
    first = _yes(engine, card, lee)
    assert first["kind"] == "posted" and first["approved_by"] == "Lee" and first["prepared_by"] == "Priya"
    second = _yes(engine, card, owner)
    assert second["kind"] == "posted"
    assert second["approved_by"] == "Lee"
    assert second["prepared_by"] == "Priya"
    assert second["text"] == first["text"]
    assert len(second["ledger"]) == 0  # nothing new is shown for a repeat


@pytest.mark.postgres_only("more than one person in one books file")
def test_undo_then_the_same_invoice_again_each_second_yes_names_its_own_approver(engine):
    owner, priya, lee = _people(engine)
    first = door.act(engine, "create_invoice", dict(INVOICE), priya, "one")
    done = _yes(engine, first, lee)
    number = done["data"]["number"]
    assert _yes(engine, first, owner)["approved_by"] == "Lee"
    undo = door.act(engine, "cancel_invoice", {"invoice": number}, owner, "undo")
    assert undo["kind"] == "card"
    assert _yes(engine, undo, owner)["approved_by"] == "owner"
    assert _yes(engine, undo, lee)["approved_by"] == "owner"
    again = door.act(engine, "create_invoice", dict(INVOICE), priya, "two")
    assert _yes(engine, again, owner)["approved_by"] == "owner"
    assert _yes(engine, again, lee)["approved_by"] == "owner"
    assert _yes(engine, first, lee)["approved_by"] == "Lee"


def test_the_same_person_saying_yes_twice_is_named_each_time(engine):
    owner = door.person(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner, "mine")
    assert _yes(engine, card, owner)["approved_by"] == "owner"
    assert _yes(engine, card, owner)["approved_by"] == "owner"
