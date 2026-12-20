"""Through the door: the owner adds Priya, she prepares, the owner approves."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import administration
from erpclaw_core import models as m
from erpclaw_core.common import now

# The door is imported inside the tests, not here: the CLI tests fake
# erpclaw_core.door through sys.modules, which only works while the real
# module was never imported, so no collection-time import may pull it in.

from bookdiff import snapshot
from conftest import IS_SQLITE_RUN
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _owner(engine) -> dict:
    from erpclaw_core import door

    return door.person(engine)


def _add_person(engine, name: str, role: str) -> dict:
    from erpclaw_core import door

    owner = _owner(engine)
    card = door.act(engine, "add_person", {"name": name, "role": role}, owner)
    assert card["kind"] == "card"
    return door.approve(engine, card["card_id"], card["digest"], owner)


@pytest.mark.postgres_only("roles and grants")
def test_conversation_16_owner_adds_priya_she_prepares_owner_approves(engine):
    from erpclaw_core import door

    posted = _add_person(engine, "Priya", "bookkeeper")
    assert posted["kind"] == "posted"
    assert posted["ledger"] == []
    priya = door.person(engine, "Priya")
    assert priya["name"] == "Priya"

    card = door.act(engine, "create_invoice", dict(INVOICE), priya)
    assert card["kind"] == "card"
    assert card["approvable"] is False
    assert card["prepared_by"] == "Priya"

    before = snapshot(engine)
    refused = door.approve(engine, card["card_id"], card["digest"], priya)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "forbidden"
    assert snapshot(engine) == before

    seen = door.waiting(engine, _owner(engine))
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["prepared_by"] == "Priya"
    assert seen[0]["approvable"] is True
    assert door.waiting(engine, priya) == []

    done = door.approve(engine, card["card_id"], card["digest"], _owner(engine))
    assert done["kind"] == "posted"
    assert done["prepared_by"] == "Priya"
    assert done["approved_by"] == "owner"
    assert done["ledger"] != []


def _second(engine, name: str, permissions) -> dict:
    from erpclaw_core import door

    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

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


@pytest.mark.postgres_only("roles and grants")  # people-change cards prepared by a second person
def test_waiting_leaves_out_own_declined_expired_and_unapprovable(engine):
    from erpclaw_core import door

    owner = _owner(engine)
    maker = _second(engine, "maker", ("view", "draft", "approve", "post"))
    own_card = door.act(engine, "add_customer", {"name": "Own Co"}, maker)
    assert own_card["kind"] == "card"
    assert door.waiting(engine, maker) == []

    declined_card = door.act(engine, "add_customer", {"name": "Gone Co"}, maker)
    out = door.decline(engine, declined_card["card_id"], owner)
    assert out["kind"] == "declined"
    assert all(c["card_id"] != declined_card["card_id"] for c in door.waiting(engine, owner))

    old_card = door.act(engine, "add_customer", {"name": "Old Co"}, maker)
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(m.approval.c.id == old_card["card_id"]).values(
            expires_at=now() - timedelta(minutes=30)))
    assert all(c["card_id"] != old_card["card_id"] for c in door.waiting(engine, owner))

    manager = _second(engine, "Sam", ("view", "draft", "approve", "post", "reverse",
                                     "close_period", "export"))
    mine = door.act(engine, "add_person", {"name": "Lee", "role": "viewer"}, manager)
    assert mine["kind"] == "card"
    assert mine["approvable"] is False
    theirs = door.act(engine, "add_person", {"name": "Bo", "role": "viewer"}, maker)
    assert theirs["kind"] == "card"
    assert theirs["approvable"] is False
    manager_ids = [c["card_id"] for c in door.waiting(engine, manager)]
    assert mine["card_id"] not in manager_ids
    assert theirs["card_id"] not in manager_ids
    owner_ids = [c["card_id"] for c in door.waiting(engine, owner)]
    assert theirs["card_id"] in owner_ids
    assert own_card["card_id"] in owner_ids
