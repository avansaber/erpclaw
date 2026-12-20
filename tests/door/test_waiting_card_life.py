"""A card that waits for another person lives its own, longer life.

Priya (view and draft) prepares an invoice that waits for the owner. Her card
lives 24 hours and its footer says so; neither the owner's new card in the
same conversation nor Priya's own next message or card ends it. A card the
preparer may approve keeps its 10 minutes. A long card is still rechecked
under locks at approval.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, text

from erpclaw_core import administration, approvals, common, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest

PRIYA_INVOICE = {
    "customer": "Initech",
    "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}],
}
INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
CONVERSATION = "conv-waiting-life"


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="Priya", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "Priya", ["view", "draft"], [cid])
    return door.person(engine), door.person(engine, "Priya"), cid


def _later(monkeypatch, minutes):
    """Move the clock the cards read forward."""
    real = common.now

    def moved():
        return real() + timedelta(minutes=minutes)

    monkeypatch.setattr(approvals, "now", moved)
    monkeypatch.setattr(common, "now", moved)


def _status(engine, card_id):
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(m.approval.c.id == card_id)).scalar_one()


def test_second_person_card_lives_past_ten_minutes(engine, monkeypatch):
    owner, priya, _ = _persons(engine)
    card = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya, CONVERSATION)
    assert card["kind"] == "card" and card["approvable"] is False
    assert card["footer"].endswith("Valid 24 hours. Rechecked before saving.")
    _later(monkeypatch, 11)
    assert _status(engine, card["card_id"]) == "pending"
    assert [c["card_id"] for c in door.waiting(engine, owner)] == [card["card_id"]]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def test_second_person_card_neither_blocks_nor_dies(engine):
    owner, priya, _ = _persons(engine)
    waiting = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya, CONVERSATION)
    assert waiting["kind"] == "card"
    mine = door.act(engine, "create_invoice", dict(INVOICE), owner, CONVERSATION)
    assert mine["kind"] == "card", mine
    assert mine["footer"].endswith("Valid 10 minutes. Rechecked before saving.")
    assert _status(engine, waiting["card_id"]) == "pending"
    assert _status(engine, mine["card_id"]) == "pending"
    assert [c["card_id"] for c in door.waiting(engine, owner)] == [waiting["card_id"]]


def test_ordinary_card_keeps_ten_minutes(engine, monkeypatch):
    owner, _, _ = _persons(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner, CONVERSATION)
    assert card["kind"] == "card" and card["approvable"] is True
    assert card["footer"].endswith("Valid 10 minutes. Rechecked before saving.")
    _later(monkeypatch, 11)
    ended = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (ended["kind"], ended["code"]) == ("refusal", "expired")
    assert ended["text"] == "That card expired after 10 minutes. Ask again and I'll prepare a fresh one."
    assert ended["text"] == approvals.GONE["expired"]


def test_long_card_expires_with_its_own_life(engine, monkeypatch):
    owner, priya, _ = _persons(engine)
    card = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya, CONVERSATION)
    _later(monkeypatch, 24 * 60 + 1)
    ended = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (ended["kind"], ended["code"]) == ("refusal", "expired")
    assert ended["text"] == "That card expired after 24 hours. Ask again and I'll prepare a fresh one."


def test_long_card_still_rechecks_under_locks(engine, monkeypatch):
    owner, priya, _ = _persons(engine)
    card = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya, CONVERSATION)
    assert card["footer"].endswith("Valid 24 hours. Rechecked before saving.")
    _later(monkeypatch, 30)
    with engine.begin() as conn:
        conn.execute(text("UPDATE party SET phone = '555 0100' WHERE name = 'Initech'"))
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert fresh["card_id"] != card["card_id"]
    assert _status(engine, card["card_id"]) == "superseded"
    assert _status(engine, fresh["card_id"]) == "pending"


def test_preparers_next_message_and_card_keep_the_waiting_card(engine):
    owner, priya, cid = _persons(engine)
    first = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya, CONVERSATION)
    assert first["kind"] == "card"
    turn = approvals._activate(engine, CONVERSATION, cid, 1, "next")
    assert turn.status == "active" and turn.set_aside == []
    second = door.act(engine, "create_invoice", dict(INVOICE), priya, CONVERSATION)
    assert second["kind"] == "card", second
    assert _status(engine, first["card_id"]) == "pending"
    assert _status(engine, second["card_id"]) == "pending"
    posted = door.approve(engine, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
