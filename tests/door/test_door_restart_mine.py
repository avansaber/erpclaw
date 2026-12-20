"""After a restart, a person still sees their own waiting cards in "mine".

Door-level: with own=True the door keeps the person's own pending, unexpired
cards even when the person may not approve them (approvable false), and keeps
the owner's own owner-only cards. The others' list and the approval rights do
not change; expiry still applies to both lists.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import plugins
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
NAME = "update_email_sender"


def _email_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    return engine


def _add(engine, name, rights):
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


def test_owner_own_owner_only_card_stays_in_own_waiting_and_posts(engine):
    _email_on(engine)
    owner = door.person(engine)
    card = door.act(engine, NAME, dict(ARGS), owner)
    assert card["kind"] == "card" and card["approvable"] is True
    seen = door.own_waiting(engine, owner)
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["approvable"] is True
    assert seen[0]["action"] == NAME
    # An own card is never on the others' list, even the owner's own.
    assert door.waiting(engine, owner) == []
    # A manager who holds manage_secrets still sees no owner-only card in "others".
    manager = _add(engine, "Priya",
                   list(administration.ROLES["manager"]) + ["manage_secrets"])
    assert [c for c in door.waiting(engine, manager) if c["action"] == NAME] == []
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"


def test_non_owner_own_owner_only_card_stays_off_both_lists(engine):
    _email_on(engine)
    admin = _add(engine, "Mail admin", ["view", "draft", "manage_secrets"])
    card = door.act(engine, NAME, dict(ARGS), admin)
    assert card["kind"] == "card"
    # Propose allows a holder of manage_secrets, but the own list keeps
    # owner-only cards for the owner only; the others' list skips them.
    assert door.own_waiting(engine, admin) == []
    assert door.waiting(engine, door.person(engine)) == []


def test_own_card_needing_another_approver_lists_for_preparer_and_approver(engine):
    owner = door.person(engine)
    clerk = _add(engine, "clerk", ("view", "draft"))
    card = door.act(engine, "create_invoice", dict(INVOICE), clerk)
    assert card["kind"] == "card" and card["approvable"] is False
    seen = door.own_waiting(engine, clerk)
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["approvable"] is False
    # A listed card never becomes an approvable one.
    refused = door.approve(engine, card["card_id"], card["digest"], clerk)
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")
    # Another person who may approve it still sees it in "others".
    others = door.waiting(engine, owner)
    assert [c["card_id"] for c in others] == [card["card_id"]]
    assert others[0]["approvable"] is True
    assert door.waiting(engine, clerk) == []


def test_expired_own_card_the_person_may_not_approve_is_left_out(engine):
    clerk = _add(engine, "clerk", ("view", "draft"))
    card = door.act(engine, "create_invoice", dict(INVOICE), clerk)
    assert card["kind"] == "card"
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(m.approval.c.id == card["card_id"]).values(
            expires_at=now() - timedelta(minutes=30)))
    assert door.own_waiting(engine, clerk) == []
