"""At the door: the waiting list of a person holds that person's own waiting cards too.

After a restart of the books server the waiting page rebuilds ``mine``
from the approvals the engine keeps. That needs the door's own-waiting
list to hold a person's own waiting cards when the person may approve
them; cards the person may not approve, decided cards and cards past
their time are still left out, as are cards only the owner may approve.
The others' list is unchanged: it still leaves out a person's own cards.

Fails on main (no own-waiting list); passes after the fix.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _second(engine, name, permissions=("view", "draft", "approve", "post")):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in permissions:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, list(permissions), [cid])
    return door.person(engine, name)


def test_own_approvable_card_is_listed_for_its_preparer(engine):
    owner = door.person(engine)
    maker = _second(engine, "maker")
    card = door.act(engine, "add_customer", {"name": "Own Co"}, maker)
    assert card["kind"] == "card"
    seen = door.own_waiting(engine, maker)
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["prepared_by"] == "maker"
    assert seen[0]["approvable"] is True
    # The others' list is unchanged: it still leaves out a person's own cards,
    # while the other approver still sees the card there.
    assert door.waiting(engine, maker) == []
    assert [c["card_id"] for c in door.waiting(engine, owner)] == [card["card_id"]]


def test_own_card_the_person_may_not_approve_stays_listed_not_approvable(engine):
    clerk = _second(engine, "clerk", ("view", "draft"))
    card = door.act(engine, "create_invoice", dict(INVOICE), clerk)
    assert card["kind"] == "card" and card["approvable"] is False
    seen = door.own_waiting(engine, clerk)
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["approvable"] is False
    refused = door.approve(engine, card["card_id"], card["digest"], clerk)
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")


def test_decided_and_expired_own_cards_are_left_out(engine):
    maker = _second(engine, "maker")
    gone = door.act(engine, "add_customer", {"name": "Gone Co"}, maker)
    # File books: only the owner decides at the door; the card still leaves the list.
    assert door.decline(engine, gone["card_id"],
                        door.person(engine) if IS_SQLITE_RUN else maker)["kind"] == "declined"
    old = door.act(engine, "add_customer", {"name": "Old Co"}, maker)
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(m.approval.c.id == old["card_id"]).values(
            expires_at=now() - timedelta(minutes=30)))
    assert door.own_waiting(engine, maker) == []
