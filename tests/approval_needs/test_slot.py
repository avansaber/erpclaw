"""The amount rule filler: a group for large amounts, none below, and off means today."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.contracts import ApprovalNeeds
from erpclaw_core.plugins import Registry

from service_plugins import install
from standin import COMMITTED, NEXT, PLANTED, reset
from test_plugins import plug

SEEN: list = []


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Leader", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "Member", ["view", "draft", "approve", "post"], [cid])
    return {name: door.person(engine, name) for name in ("Leader", "Member", "owner")}


def _install_planted(engine, monkeypatch):
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED], approval_amounts=["planted_money"]))


def _plant_filler(engine, monkeypatch, fn):
    from erpclaw_core.plugins import REGISTRY, install_record

    p = plug("testrules", slots={"approval_rules": fn})
    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [p])
    monkeypatch.setitem(REGISTRY.plugins, p.name, p)
    if "approval_rules" not in REGISTRY.slots:
        monkeypatch.setitem(REGISTRY.slots, "approval_rules", {})
    monkeypatch.setitem(REGISTRY.slots["approval_rules"], p.name, fn)
    with engine.begin() as conn:
        install_record(conn, p)
    return p


def _filler_for(leader_id: str, threshold: str):
    def filler(ctx, contract_name, amount_text, currency, preparer_id):
        SEEN.append((contract_name, amount_text, currency, preparer_id))
        if Decimal(amount_text) >= Decimal(threshold):
            return ([leader_id], "Leader (planted from 1,000.00)")
        return None

    return filler


def _stored_needs(engine, card_id: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one()
        return json.loads(row["card_json"]).get("needs")


def test_large_amount_waits_for_group_small_follows_today(engine, monkeypatch):
    persons = _persons(engine)
    _install_planted(engine, monkeypatch)
    leader, member = persons["Leader"], persons["Member"]
    SEEN.clear()
    _plant_filler(engine, monkeypatch, _filler_for(leader["id"], "1000.00"))
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"))
    big = door.act(engine, "planted_money", {"note": "big"}, member)
    assert big["kind"] == "card"
    assert _stored_needs(engine, big["card_id"]) == {"amount": "2400.00", "approvers": [leader["id"]],
                                                     "waits_for": "Leader (planted from 1,000.00)"}
    assert SEEN[-1] == ("planted_money", "2400.00", "USD", member["id"])
    assert big["approvable"] is False
    assert [c["card_id"] for c in door.waiting(engine, member)] == []
    assert [c["card_id"] for c in door.waiting(engine, leader)] == [big["card_id"]]
    refused = door.approve(engine, big["card_id"], big["digest"], member)
    assert refused["kind"] == "refusal" and refused["code"] == "forbidden"
    assert refused["text"] == "That card waits for Leader (planted from 1,000.00); nothing was saved."
    done_big = door.approve(engine, big["card_id"], big["digest"], leader)
    assert done_big["kind"] == "posted"
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("650.00"))
    small = door.act(engine, "planted_money", {"note": "small"}, member)
    assert small["kind"] == "card"
    assert _stored_needs(engine, small["card_id"]) == {"amount": "650.00"}
    assert small["approvable"] is True
    done = door.approve(engine, small["card_id"], small["digest"], member)
    assert done["kind"] == "posted"


def test_plugin_off_means_today(engine, monkeypatch):
    from erpclaw_core.plugins import disable_plugin

    persons = _persons(engine)
    _install_planted(engine, monkeypatch)
    leader, member = persons["Leader"], persons["Member"]
    _plant_filler(engine, monkeypatch, _filler_for(leader["id"], "1000.00"))
    with engine.begin() as conn:
        disable_plugin(conn, "testrules")
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"))
    made = door.act(engine, "planted_money", {"note": "off"}, member)
    assert made["kind"] == "card"
    assert _stored_needs(engine, made["card_id"]) == {"amount": "2400.00"}
    assert made["approvable"] is True
    done = door.approve(engine, made["card_id"], made["digest"], member)
    assert done["kind"] == "posted"


def test_changed_rule_remakes_card(engine, monkeypatch):
    from erpclaw_core.plugins import REGISTRY

    persons = _persons(engine)
    _install_planted(engine, monkeypatch)
    leader, member = persons["Leader"], persons["Member"]
    _plant_filler(engine, monkeypatch, _filler_for(leader["id"], "1000.00"))
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"))
    made = door.act(engine, "planted_money", {"note": "rule-change"}, member)
    assert made["kind"] == "card"
    # The rule changes: the same amount now waits for nobody.
    monkeypatch.setitem(REGISTRY.slots["approval_rules"], "testrules",
                        _filler_for(leader["id"], "5000.00"))
    out = door.approve(engine, made["card_id"], made["digest"], leader)
    assert out["kind"] == "card" and out["replaces"] is True
    assert COMMITTED == []
    assert _stored_needs(engine, out["card_id"]) == {"amount": "2400.00"}
    with engine.connect() as conn:
        status = conn.execute(select(m.approval.c.status).where(
            m.approval.c.id == made["card_id"])).scalar_one()
        assert status == "superseded"
