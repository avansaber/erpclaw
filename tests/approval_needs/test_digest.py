"""The digest covers the need, a changed need remakes the card, and the preparer path."""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import administration, approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.contracts import ApprovalNeeds
from conftest import IS_SQLITE_RUN

from service_plugins import install
from standin import COMMITTED, NEXT, SEEN_COMMIT, SEEN_PREPARERS, PLANTED, reset
from test_plugins import plug
import pytest


def _add(engine, name, perms):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in perms:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, perms, [cid])


def _persons(engine, names=("Ava", "Ben")):
    for name in names:
        _add(engine, name, ["view", "draft", "approve", "post", "close_period"])
    return {name: door.person(engine, name) for name in (*names, "owner")}


def _install_amount(engine, monkeypatch):
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED], approval_amounts=["planted_money"]))


def _stored(engine, card_id: str):
    with engine.connect() as conn:
        row = conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one()
        return dict(row)


def test_another_need_or_amount_has_another_digest(engine, monkeypatch):
    persons = _persons(engine)
    _install_amount(engine, monkeypatch)
    ava = persons["Ava"]
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"), rights=("close_period",),
                                  approvers=(ava["id"],), waits_for="Ava (planted from 2,400.00)")
    made = door.act(engine, "planted_money", {"note": "same"}, ava)
    assert made["kind"] == "card"
    row = _stored(engine, made["card_id"])
    card = {"id": row["id"], "principal_id": row["principal_id"], "company_id": row["company_id"],
            "conversation_id": row["conversation_id"], "contract": row["contract"],
            "contract_version": row["contract_version"], "policy_version": row["policy_version"],
            "impl_version": row["impl_version"], "nonce": row["nonce"],
            "operation_key": row["operation_key"], "expires_at": row["expires_at"]}
    args = json.loads(row["args_json"])
    rs = json.loads(row["read_set_json"])
    base = json.loads(row["card_json"])
    assert approvals.digest(approvals._fields(card, args, rs, base)) == row["digest"]
    other_rights = dict(base, needs={**base["needs"], "rights": []})
    assert approvals.digest(approvals._fields(card, args, rs, other_rights)) != row["digest"]
    other_amount = dict(base, needs={**base["needs"], "amount": "650.00"})
    assert approvals.digest(approvals._fields(card, args, rs, other_amount)) != row["digest"]
    other_group = dict(base, needs={**base["needs"], "approvers": [], "waits_for": "nobody"})
    assert approvals.digest(approvals._fields(card, args, rs, other_group)) != row["digest"]


def test_changed_need_between_propose_and_approval_remakes_card(engine, monkeypatch):
    persons = _persons(engine)
    _install_amount(engine, monkeypatch)
    ava, ben = persons["Ava"], persons["Ben"]
    first_group = ((persons["owner"]["id"], ben["id"]) if IS_SQLITE_RUN
                   else (ava["id"], ben["id"]))  # file books: the owner is the approver at the door
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("2400.00"), rights=("close_period",),
                                  approvers=first_group, waits_for="Ava and Ben")
    made = door.act(engine, "planted_money", {"note": "remake"}, ava)
    assert made["kind"] == "card"
    # The need changes before approval: another amount and another group.
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("650.00"), approvers=(ben["id"],), waits_for="Ben")
    out = door.approve(engine, made["card_id"], made["digest"],
                       persons["owner"] if IS_SQLITE_RUN else ava)  # file books: only the owner approves
    assert out["kind"] == "card"
    assert out["replaces"] is True
    assert COMMITTED == []
    fresh = _stored(engine, out["card_id"])
    assert fresh["status"] == "pending"
    assert json.loads(fresh["card_json"])["needs"] == {"amount": "650.00", "approvers": [ben["id"]],
                                                       "waits_for": "Ben"}
    old = _stored(engine, made["card_id"])
    assert old["status"] == "superseded"


def test_preparer_seen_at_propose_recheck_and_commit(engine, monkeypatch):
    persons = _persons(engine)
    _install_amount(engine, monkeypatch)
    ava, ben = persons["Ava"], persons["Ben"]
    NEXT["needs"] = ApprovalNeeds(amount=Decimal("100.00"))
    made = door.act(engine, "planted_money", {"note": "prep"}, ava)
    assert made["kind"] == "card"
    assert SEEN_PREPARERS == [ava["id"]]
    done = door.approve(engine, made["card_id"], made["digest"],
                        persons["owner"] if IS_SQLITE_RUN else ben)  # file books: only the owner approves
    assert done["kind"] == "posted"
    assert SEEN_PREPARERS == [ava["id"], ava["id"]]
    assert SEEN_COMMIT == [ava["id"]]
    assert COMMITTED != []


def test_preparer_absent_outside_card_path(engine, monkeypatch):
    from erpclaw_core.common import company_ctx

    persons = _persons(engine)
    _install_amount(engine, monkeypatch)
    NEXT["needs"] = ApprovalNeeds(rights=("close_period",))
    reset()
    NEXT["needs"] = ApprovalNeeds(rights=("close_period",))
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert "preparer_id" not in ctx.extra
        card = approvals._preview(ctx, PLANTED, PLANTED.input_model(note="direct"))
        assert card["needs"] == {"rights": ["close_period"]}
    assert SEEN_PREPARERS == [None]


def test_amount_kept_at_books_scale(engine, monkeypatch):
    from erpclaw_core.common import company_ctx

    persons = _persons(engine)
    _install_amount(engine, monkeypatch)
    with engine.connect() as conn:
        currency = company_ctx(conn).currency
    assert currency == "USD"
    for given, kept in ((Decimal("2400"), "2400.00"), (Decimal("2400.5"), "2400.50"),
                        (Decimal("2400.00"), "2400.00")):
        reset()
        NEXT["needs"] = ApprovalNeeds(amount=given)
        made = door.act(engine, "planted_money", {"note": f"scale-{kept}"}, persons["Ava"])
        assert made["kind"] == "card"
        assert _stored(engine, made["card_id"])
        row = _stored(engine, made["card_id"])
        assert json.loads(row["card_json"])["needs"] == {"amount": kept}
