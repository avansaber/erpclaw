"""A second repeating invoice for the same customer and the same lines gets one warning that names the first one."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m


def _card(engine, owner, **fields) -> dict:
    card = door.act(engine, "create_recurring_invoice",
                    {"customer": "Hooli", "unit": "month", "start_date": "2026-12-01", **fields}, owner)
    assert card["kind"] == "card", card
    return card


def _post(engine, owner, card) -> str:
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


@pytest.fixture
def owner(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    return door.person(engine)


def test_a_second_schedule_for_the_same_customer_and_amount_names_the_first(engine, owner):
    lines = [{"item": "Copper Wire", "quantity": "2", "rate": "100.00"}]
    first = _card(engine, owner, items=lines)
    assert not [w for w in first["warnings"] if "already bills" in w]
    number = _post(engine, owner, first)
    second = _card(engine, owner, items=lines)
    said = [w for w in second["warnings"] if "already bills" in w]
    assert said == [f"{number} already bills Hooli 200.00 (monthly). This one bills the same again."]
    other = _card(engine, owner, items=[{"item": "Copper Wire", "quantity": "3", "rate": "100.00"}])
    assert not [w for w in other["warnings"] if "already bills" in w]
    with engine.connect() as conn:  # the door's card leaves out the figures of the warnings; the stored card has them
        stored = json.loads(conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == second["card_id"])).scalar_one())
    amounts = [a for a in stored["amounts"] if a["where"] == "warnings"]
    assert any(a["value"] == "200.00" for a in amounts), stored["amounts"]
