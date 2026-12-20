"""The consent card shows no Yes to a person who cannot approve it.

A card is approvable for a person only when that person holds every right
its approval needs, including manage_secrets for consent_hosted_model:
no Yes button and no place on that person's waiting page otherwise.

Fails on main (rights_to_approve omits manage_secrets, so a manager sees
the card as approvable and in waiting, while approve refuses forbidden);
passes after the fix.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration, approvals, door, models as m, principals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.hosted_consent import route_fields
from erpclaw_core.plugins import REGISTRY

MANAGER_RIGHTS = ["view", "draft", "approve", "post", "reverse", "close_period", "export"]


def _manager(engine, name="Priya"):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        token = administration.add_principal(conn, name, MANAGER_RIGHTS, [cid])
        return principals.authenticate(conn, token)


def _fresh(engine, who):
    with engine.connect() as conn:
        return principals.by_id(conn, who["id"])


def _owner(engine):
    with engine.connect() as conn:
        return principals.owner(conn)


def _route():
    return route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai")


def _propose_consent(engine, principal):
    return approvals.propose(
        engine, REGISTRY.contracts["consent_hosted_model"], _route(), principal=principal
    )


def test_rights_to_approve_consent_needs_manage_secrets():
    assert principals.rights_to_approve("consent_hosted_model") == (
        "approve", "post", "manage_secrets")


@pytest.mark.postgres_only("roles and grants")
def test_consent_card_not_in_manager_waiting(engine):
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = _propose_consent(engine, own)
    assert card.status == "card"
    assert door.waiting(engine, manager) == []


@pytest.mark.postgres_only("roles and grants")
def test_consent_card_not_approvable_for_manager(engine):
    import json

    from sqlalchemy import select as _select

    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = _propose_consent(engine, own)
    assert card.status == "card"
    with engine.connect() as conn:
        row = dict(conn.execute(_select(m.approval).where(
            m.approval.c.id == card.approval_id)).mappings().one())
    shown = door._card_result(engine, row["id"], row["digest"], row["contract"],
                              json.loads(row["card_json"]), json.loads(row["args_json"]),
                              False, manager)
    assert shown["approvable"] is False


@pytest.mark.postgres_only("roles and grants")
def test_manager_cannot_approve_consent_but_owner_can(engine):
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = _propose_consent(engine, own)
    assert card.status == "card"
    with pytest.raises(Refusal) as exc:
        approvals.approve(engine, card.approval_id, card.digest, principal=manager)
    assert exc.value.code == "forbidden"
    done = approvals.approve(engine, card.approval_id, card.digest,
                             principal=_fresh(engine, own))
    assert done.status == "committed"


@pytest.mark.postgres_only("roles and grants")
def test_owner_waiting_holds_manager_consent_card_as_approvable(engine):
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = _propose_consent(engine, manager)
    assert card.status == "card"
    seen = door.waiting(engine, own)
    assert [c["card_id"] for c in seen] == [card.approval_id]
    assert seen[0]["approvable"] is True
