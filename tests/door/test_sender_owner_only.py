"""Only the owner is offered update_email_sender.

Fails on main, passes after the fix:
- door.tools offers update_email_sender to a holder of manage_secrets (the
  owner), who can prepare its card.
- A manager and a bookkeeper are not offered it; their call is refused at
  propose with owner_only, and no card is stored.
- The check is the manage_secrets right, not a role name: a non-owner holding
  it is offered the action and can prepare its card (the commit still refuses).
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import plugins
import pytest

ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
NAME = "update_email_sender"
REFUSAL_TEXT = "Only the owner may change email sender settings."


def _email_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    return engine


def _add(engine, name, rights):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _sender_cards(engine) -> list:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.id).where(m.approval.c.contract == NAME)).all()


def test_owner_is_offered_the_sender_action_and_prepares_its_card(engine):
    _email_on(engine)
    owner = door.person(engine)
    assert NAME in _offered(engine, owner)
    card = door.act(engine, NAME, dict(ARGS), owner)
    assert card["kind"] == "card" and card["approvable"] is True


@pytest.mark.postgres_only("roles and grants")
def test_manager_is_not_offered_and_is_refused_at_propose(engine):
    _email_on(engine)
    manager = _add(engine, "Priya", administration.ROLES["manager"])
    assert NAME not in _offered(engine, manager)
    refused = door.act(engine, NAME, dict(ARGS), manager)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "owner_only"
    assert refused["text"] == REFUSAL_TEXT
    assert _sender_cards(engine) == []


@pytest.mark.postgres_only("roles and grants")
def test_bookkeeper_is_not_offered_and_is_refused_at_propose(engine):
    _email_on(engine)
    keeper = _add(engine, "Theo", administration.ROLES["bookkeeper"])
    assert NAME not in _offered(engine, keeper)
    refused = door.act(engine, NAME, dict(ARGS), keeper)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "owner_only"
    assert refused["text"] == REFUSAL_TEXT
    assert _sender_cards(engine) == []


@pytest.mark.postgres_only("roles and grants")
def test_a_non_owner_with_the_right_is_offered_and_prepares(engine):
    _email_on(engine)
    admin = _add(engine, "Mail admin", ["view", "draft", "manage_secrets"])
    assert NAME in _offered(engine, admin)
    card = door.act(engine, NAME, dict(ARGS), admin)
    assert card["kind"] == "card"
