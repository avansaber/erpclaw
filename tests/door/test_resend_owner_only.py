"""resend_message is owner-only at the door, before it is ever switched on.

With resend_message switched on inside the test:
- OWNER_ONLY holds both update_email_sender and resend_message.
- The owner is offered resend_message and prepares its card.
- A manager is not offered it; their propose is refused at the door with
  owner_only and the commit's sentence, and no card is stored.
- A non-owner holding every grant is still not offered it and still refused:
  the check is the owner's identity, not a right (unlike update_email_sender).

With it off, as today, nothing changes: it is not offered, and propose
answers as today (the door hides a planned action).
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from erpclaw_core import administration, door, outbox, plugins
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
import pytest

NAME = "resend_message"
REFUSAL_TEXT = "Only the owner may send a message again."


def _switch_on(monkeypatch) -> None:
    monkeypatch.setattr(plugins.REGISTRY.contracts[NAME], "planned", None)
    monkeypatch.setattr(outbox, "PLANNED", None)


def _switch_off(monkeypatch) -> None:
    monkeypatch.setattr(plugins.REGISTRY.contracts[NAME], "planned", "Core")
    monkeypatch.setattr(outbox, "PLANNED", "Core")


def _add(engine, name, rights):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _resend_cards(engine) -> list:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.id).where(m.approval.c.contract == NAME)).all()


def _seed(engine, status="failed") -> str:
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        oid = outbox.enqueue(
            ctx, "send_message", "customer@example.test", "Invoice INV-2026-00007",
            "Your approved invoice total is 125.00 USD.", new_id(),
            sender=outbox.SenderSnapshot(
                "books@example.test", "Company Books", "reply@example.test", None),
            attachments=())
        conn.execute(m.outbox.update().where(m.outbox.c.id == oid).values(
            status=status, tries=4, next_try_at=now() + timedelta(hours=6),
            first_failed_at=now(), detail="the mail server could not be reached"))
    return oid


def test_owner_only_holds_both_actions():
    assert "update_email_sender" in door.OWNER_ONLY
    assert NAME in door.OWNER_ONLY


def test_owner_is_offered_and_prepares_its_card(engine, monkeypatch):
    _switch_on(monkeypatch)
    owner = door.person(engine)
    assert NAME in _offered(engine, owner)
    oid = _seed(engine)
    card = door.act(engine, NAME, {"message": oid}, owner)
    assert card["kind"] == "card" and card["approvable"] is True
    assert _resend_cards(engine) != []


@pytest.mark.postgres_only("roles and grants")
def test_manager_is_not_offered_and_is_refused_at_propose(engine, monkeypatch):
    _switch_on(monkeypatch)
    manager = _add(engine, "Priya", administration.ROLES["manager"])
    assert NAME not in _offered(engine, manager)
    oid = _seed(engine)
    refused = door.act(engine, NAME, {"message": oid}, manager)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "owner_only"
    assert refused["text"] == REFUSAL_TEXT
    assert _resend_cards(engine) == []


@pytest.mark.postgres_only("roles and grants")
def test_non_owner_with_every_grant_is_still_not_offered_and_refused(engine, monkeypatch):
    _switch_on(monkeypatch)
    helper = _add(engine, "helper", list(m.PERMISSIONS))
    assert NAME not in _offered(engine, helper)
    oid = _seed(engine)
    refused = door.act(engine, NAME, {"message": oid}, helper)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "owner_only"
    assert refused["text"] == REFUSAL_TEXT
    assert _resend_cards(engine) == []


def test_unknown_principal_falls_through_to_the_usual_path(engine, monkeypatch):
    _switch_on(monkeypatch)
    oid = _seed(engine)
    ghost = {"id": new_id(), "name": "ghost"}
    result = door.act(engine, NAME, {"message": oid}, ghost)
    assert result["kind"] == "refusal"
    assert result["code"] != "owner_only"
    assert _resend_cards(engine) == []


@pytest.mark.postgres_only("roles and grants")
def test_off_it_is_not_offered_and_propose_answers_as_today(engine, monkeypatch):
    _switch_off(monkeypatch)
    owner = door.person(engine)
    manager = _add(engine, "Priya", administration.ROLES["manager"])
    assert NAME not in _offered(engine, owner)
    assert NAME not in _offered(engine, manager)
    oid = _seed(engine)
    for person in (owner, manager):
        answered = door.act(engine, NAME, {"message": oid}, person)
        assert answered["kind"] == "nothing_fits", answered
    assert _resend_cards(engine) == []
