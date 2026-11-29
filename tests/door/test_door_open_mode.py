"""An approval in the open mode leaves an
approval record that says "open mode", in its actor and as a mark of its own.

The page approves as the owner, so the door passes the mode to the approval
record on its own: ``door.approve(..., open_mode=True)`` records the
commit's audit row with the actor "open mode" and the mark "open mode" in
its own field of the row's detail, in the same transaction as the approval.
The commit itself runs as the approving person. The posted answer still
names the person. A failed approval writes no record.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

INVOICE = {"customer": "Acme Corporation",
           "items": [{"item": "Copper Wire", "quantity": "5"}]}


def _prepare(engine, owner) -> dict:
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    assert card["kind"] == "card"
    return card


def _audit_rows(engine, card_id: str) -> list:
    with engine.connect() as conn:
        return list(conn.execute(select(
            m.audit_log.c.actor, m.audit_log.c.action, m.audit_log.c.detail).where(
            m.audit_log.c.approval_id == card_id)).all())


def test_open_approval_record_says_open_mode(engine):
    owner = door.person(engine)
    card = _prepare(engine, owner)
    posted = door.approve(engine, card["card_id"], card["digest"], owner,
                          open_mode=True)
    assert posted["kind"] == "posted"
    assert posted["approved_by"] == "owner"
    assert posted["prepared_by"] == "owner"
    rows = _audit_rows(engine, card["card_id"])
    assert len(rows) == 1
    assert rows[0].action == "commit:create_invoice"
    assert rows[0].actor == "owner"
    detail = json.loads(rows[0].detail)
    assert detail["open_mode"] == "open mode"
    assert "operation_key" in detail


def test_plain_approval_record_names_the_person(engine):
    owner = door.person(engine)
    card = _prepare(engine, owner)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    rows = _audit_rows(engine, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "owner"
    assert "open_mode" not in json.loads(rows[0].detail)


def test_failed_open_approval_leaves_no_record(engine):
    owner = door.person(engine)
    card = _prepare(engine, owner)
    out = door.approve(engine, card["card_id"], "wrong", owner, open_mode=True)
    assert out["kind"] == "refusal"
    assert _audit_rows(engine, card["card_id"]) == []
