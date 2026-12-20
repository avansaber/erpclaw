"""The door, the lists and the approval agree on a stated need."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import administration, approval_needs, door
from erpclaw_core import models as m
from erpclaw_core.contracts import ApprovalNeeds

from bookdiff import snapshot
from service_plugins import install
from standin import NEXT, PLANTED, reset
from test_plugins import plug
import pytest


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Ava", ["view", "draft", "approve", "post", "close_period"], [cid])
        administration.add_principal(conn, "Ben", ["view", "draft", "approve", "post", "close_period"], [cid])
        administration.add_principal(conn, "Cara", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "Dan", ["view", "draft", "approve", "post"], [cid])
    return {name: door.person(engine, name) for name in ("Ava", "Ben", "Cara", "Dan", "owner")}


def _install(engine, monkeypatch):
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED], approval_amounts=["planted_money"]))


def _needs(ava_id: str, cara_id: str) -> ApprovalNeeds:
    return ApprovalNeeds(amount=Decimal("2400.00"), rights=("close_period",),
                         approvers=(ava_id, cara_id), waits_for="Ava and Cara (planted from 2,400.00)")


def _expected(engine, viewer_id: str, company_id: str, needs_dict: dict) -> bool:
    with engine.connect() as conn:
        return approval_needs.may_approve(conn, viewer_id, company_id, "planted_money", needs_dict)


def _card_dict(engine, card_id: str) -> dict:
    with engine.connect() as conn:
        row = conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one()
        return json.loads(row["card_json"])


def _run_case(engine, monkeypatch, preparer_name: str):
    persons = _persons(engine)
    _install(engine, monkeypatch)
    ava, ben, cara, dan = (persons[n] for n in ("Ava", "Ben", "Cara", "Dan"))
    NEXT["needs"] = _needs(ava["id"], cara["id"])
    preparer = persons[preparer_name]
    made = door.act(engine, "planted_money", {"note": f"case-{preparer_name}"}, preparer)
    assert made["kind"] == "card"
    card_id, digest = made["card_id"], made["digest"]
    stored = _card_dict(engine, card_id)
    needs_dict = stored.get("needs")
    assert needs_dict == {"amount": "2400.00", "rights": ["close_period"],
                          "approvers": sorted([ava["id"], cara["id"]]),
                          "waits_for": "Ava and Cara (planted from 2,400.00)"}
    assert "needs" not in made
    company_id = stored["company_id"] if "company_id" in stored else None
    with engine.connect() as conn:
        company_id = conn.execute(select(m.approval.c.company_id).where(
            m.approval.c.id == card_id)).scalar_one()
    # Each viewer: the flag, the lists and the approval say the same.
    for name in ("Ava", "Ben", "Cara", "Dan"):
        viewer = persons[name]
        want = _expected(engine, viewer["id"], company_id, needs_dict)
        seen_flag = door._card_result(engine, card_id, digest, "planted_money", stored,
                                      {"note": f"case-{preparer_name}"}, False, viewer)["approvable"]
        assert seen_flag is want, name
        if name != preparer_name:
            in_waiting = [c["card_id"] for c in door.waiting(engine, viewer)]
            assert (card_id in in_waiting) is want, name
        else:
            mine = door.own_waiting(engine, viewer)
            found = [c for c in mine if c["card_id"] == card_id]
            assert len(found) == 1
            assert found[0]["approvable"] is want
    # Ineligible first: each refusal leaves the card waiting and writes nothing.
    before = snapshot(engine)
    for name in ("Ben", "Cara", "Dan"):
        viewer = persons[name]
        if _expected(engine, viewer["id"], company_id, needs_dict):
            continue
        out = door.approve(engine, card_id, digest, viewer)
        assert out["kind"] == "refusal" and out["code"] == "forbidden", name
        if name == "Ben":
            assert out["text"] == "That card waits for Ava and Cara (planted from 2,400.00); nothing was saved."
        else:
            assert "close_period" in out["text"] and "nothing was saved" in out["text"], out["text"]
        assert snapshot(engine) == before
        with engine.connect() as conn:
            status = conn.execute(select(m.approval.c.status).where(
                m.approval.c.id == card_id)).scalar_one()
            assert status == "pending"
    # Eligible: Ava approves and it posts.
    done = door.approve(engine, card_id, digest, ava)
    assert done["kind"] == "posted"


@pytest.mark.postgres_only("roles and grants")
def test_agreement_with_preparer_in_group(engine, monkeypatch):
    _run_case(engine, monkeypatch, "Ava")


@pytest.mark.postgres_only("roles and grants")
def test_agreement_with_preparer_out_of_group(engine, monkeypatch):
    _run_case(engine, monkeypatch, "Ben")
