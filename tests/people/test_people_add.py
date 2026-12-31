"""The add_person card writes nothing but itself, then adds the person with exactly the role's rights."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

from bookdiff import assert_changes, snapshot
import pytest


def owner(engine) -> dict:
    with engine.connect() as conn:
        return pr.owner(conn)


def grants_of(engine, name: str) -> list[str]:
    with engine.connect() as conn:
        cid = company_ctx(conn).company_id
        pid = conn.execute(select(m.principal.c.id).where(m.principal.c.name == name)).scalar_one()
        return sorted(conn.execute(select(m.principal_grant.c.permission).where(
            m.principal_grant.c.principal_id == pid, m.principal_grant.c.company_id == cid)).scalars())


ROLES = {
    "viewer": ["view"],
    "bookkeeper": ["view", "draft"],
    "manager": ["view", "draft", "approve", "post", "reverse", "close_period", "export"],
    "owner": list(m.PERMISSIONS),
}


@pytest.mark.postgres_only("roles and grants")
def test_add_person_card_writes_nothing_but_its_approval(engine):
    own = owner(engine)
    before = snapshot(engine)
    card = approvals.propose(engine, REGISTRY.contracts["add_person"],
                             {"name": "CardOnly", "role": "viewer"}, principal=own)
    assert card.status == "card"
    assert card.card["title"] == "Add a person"
    assert card.card["amounts"] == []
    assert card.card["books"] == ["Nothing is posted."]
    assert "business_date" not in card.card
    assert_changes(before, snapshot(engine), {
        "approval": {"added": [{"contract": "add_person", "status": "pending"}]},
    })


@pytest.mark.postgres_only("roles and grants")
def test_owner_approves_the_three_card_roles_with_exact_rights_and_no_ledger(engine):
    display = {"viewer": "Read only", "bookkeeper": "Bookkeeper", "manager": "Manager"}
    for role, expect in ROLES.items():
        if role == "owner":
            continue  # the owner role is refused before a card (test_add_person_owner_refused.py)
        name = f"Role_{role}"
        own = owner(engine)
        before = snapshot(engine)
        card = approvals.propose(engine, REGISTRY.contracts["add_person"],
                                 {"name": name, "role": role}, principal=own)
        assert card.status == "card"
        lines = dict(card.card["lines"])
        assert lines["Name"] == name
        assert lines["Role"] == display[role]
        assert "May" in lines and "May not" in lines
        own2 = owner(engine)
        out = approvals.approve(engine, card.approval_id, card.digest, principal=own2)
        assert out.status == "committed", out.text
        assert out.text == f"Added {name} as a {role}."
        assert out.data == {"name": name, "role": role}
        assert grants_of(engine, name) == sorted(expect)
        with engine.connect() as conn:
            row = conn.execute(select(m.principal).where(m.principal.c.name == name)).mappings().one()
            assert row["kind"] == "person"
            assert row["disabled"] is False
            assert row["grants_version"] == 1
            assert row["token_sha256"] is None
        after = snapshot(engine)
        assert_changes(before, after, {
            "approval": {"added": [{"contract": "add_person", "status": "consumed"}]},
            "principal": {"added": [{"name": name, "kind": "person", "disabled": False,
                                     "grants_version": 1, "token_sha256": None}]},
            "principal_grant": {"added": [{"permission": p} for p in expect]},
            "audit_log": {"added": [{"action": "add_person"}, {"action": "commit:add_person"}]},
            "operation_outcome": {"added": [{"status": "committed"}]},
        })
