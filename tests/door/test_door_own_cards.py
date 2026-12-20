"""A person ends only that person's waiting cards.

A conversation id comes from the chat side and is no sign-in: two persons
may send the same one. The door keeps one waiting card per conversation and
a new card ends the one before it. A card of one person must never end the
waiting card of another: while another person's card still waits, the
conversation is not this person's, and nothing changes. A person's own new
card still sets that person's waiting card aside. A card parked for
another person (one that waits for that person to approve it) stays: a new
card is made beside it.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _person(engine, name: str, rights: tuple[str, ...]) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in rights:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


def _status(engine, card_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(
            m.approval.c.id == card_id)).scalar_one()


def _count(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.approval.c.id)).all())


def test_another_persons_card_in_the_same_conversation_is_never_ended(engine):
    owner = door.person(engine)
    # a clerk who may approve the card: it waits in the conversation, not parked
    clerk = _person(engine, "clerk", ("view", "draft", "approve", "post"))
    conversation = str(uuid.uuid4())
    theirs = door.act(engine, "create_invoice", dict(INVOICE), clerk, conversation)
    assert theirs["kind"] == "card"
    cards_before = _count(engine)
    mine = door.act(engine, "add_customer", {"name": "Second Customer"}, owner, conversation)
    assert mine["kind"] == "refusal" and mine["code"] == "no_conversation"
    assert _status(engine, theirs["card_id"]) == "pending"
    assert _count(engine) == cards_before
    posted = door.approve(engine, theirs["card_id"], theirs["digest"], owner)
    assert posted["kind"] == "posted"
    after = door.act(engine, "add_customer", {"name": "Second Customer"}, owner, conversation)
    assert after["kind"] == "card"


def test_a_card_parked_for_another_person_stays_beside_a_new_card(engine):
    owner = door.person(engine)
    clerk = _person(engine, "clerk", ("view", "draft"))
    conversation = str(uuid.uuid4())
    theirs = door.act(engine, "create_invoice", dict(INVOICE), clerk, conversation)
    assert theirs["kind"] == "card" and theirs["approvable"] is False
    mine = door.act(engine, "add_customer", {"name": "Second Customer"}, owner, conversation)
    assert mine["kind"] == "card" and mine["replaces"] is False
    assert _status(engine, theirs["card_id"]) == "pending"
    assert _status(engine, mine["card_id"]) == "pending"
    posted = door.approve(engine, theirs["card_id"], theirs["digest"], owner)
    assert posted["kind"] == "posted"


def test_my_own_new_card_still_sets_my_waiting_card_aside(engine):
    owner = door.person(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "add_customer", {"name": "First Customer"}, owner, conversation)
    second = door.act(engine, "add_customer", {"name": "Second Customer"}, owner, conversation)
    assert second["kind"] == "card" and second["replaces"] is True
    assert _status(engine, first["card_id"]) == "superseded"
    assert _status(engine, second["card_id"]) == "pending"


def test_another_persons_card_that_no_longer_waits_does_not_block(engine):
    owner = door.person(engine)
    # a clerk who may approve the card: it waits in the conversation, not parked
    clerk = _person(engine, "clerk", ("view", "draft", "approve", "post"))
    conversation = str(uuid.uuid4())
    theirs = door.act(engine, "create_invoice", dict(INVOICE), clerk, conversation)
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(m.approval.c.id == theirs["card_id"]).values(
            expires_at=now() - timedelta(minutes=1)))
    mine = door.act(engine, "add_customer", {"name": "Second Customer"}, owner, conversation)
    assert mine["kind"] == "card" and mine["replaces"] is False
    assert _status(engine, theirs["card_id"]) == "expired"
    assert _status(engine, mine["card_id"]) == "pending"
