"""The add_person card's shape and its input rules: trimming, length, the exact roles, and the no-date contract."""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from erpclaw_core import administration as admin
from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY


def owner(engine) -> dict:
    with engine.connect() as conn:
        return pr.owner(conn)


def fresh(engine, who: dict) -> dict:
    with engine.connect() as conn:
        return pr.by_id(conn, who["id"])


def propose(engine, name: str, role: str):
    return approvals.propose(engine, REGISTRY.contracts["add_person"],
                             {"name": name, "role": role}, principal=fresh(engine, owner(engine)))


@pytest.mark.postgres_only("roles and grants")
def test_add_person_trims_the_name(engine):
    card = propose(engine, "  Priya  ", "bookkeeper")
    assert card.status == "card"
    assert dict(card.card["lines"])["Name"] == "Priya"
    out = approvals.approve(engine, card.approval_id, card.digest, principal=fresh(engine, owner(engine)))
    assert out.status == "committed"
    assert out.text == "Added Priya as a bookkeeper."
    assert out.data == {"name": "Priya", "role": "bookkeeper"}
    with engine.connect() as conn:
        assert conn.execute(select(m.principal.c.name).where(
            m.principal.c.name == "Priya")).scalar_one() == "Priya"


def test_blank_and_overlong_names_are_refused():
    with pytest.raises(ValidationError):
        admin.AddPerson.model_validate({"name": "   ", "role": "viewer"})
    with pytest.raises(ValidationError):
        admin.AddPerson.model_validate({"name": "x" * 101, "role": "viewer"})
    assert admin.AddPerson.model_validate({"name": "x" * 100, "role": "viewer"}).name == "x" * 100


def test_roles_map_to_the_exact_rights():
    assert admin.ROLES == {
        "viewer": ("view",),
        "bookkeeper": ("view", "draft"),
        "manager": ("view", "draft", "approve", "post", "reverse", "close_period", "export"),
        "owner": tuple(m.PERMISSIONS),
    }


def test_add_person_takes_no_date_and_posts_nothing():
    contract = REGISTRY.contracts["add_person"]
    assert contract.moves_money is False
    assert contract.no_date_reason == {"en": "adding a person posts nothing."}
    assert admin.AddPerson.model_validate({"name": "X", "role": "viewer"}).takes_no_date(None) is True


@pytest.mark.postgres_only("roles and grants")
def test_card_shape_for_each_role(engine):
    display = {"viewer": "Read only", "bookkeeper": "Bookkeeper", "manager": "Manager", "owner": "Owner"}
    for role in ("viewer", "bookkeeper", "manager", "owner"):
        card = propose(engine, f"Shape_{role}", role)
        assert card.status == "card"
        assert card.card["title"] == "Add a person"
        lines = dict(card.card["lines"])
        assert lines["Name"] == f"Shape_{role}"
        assert lines["Role"] == display[role]
        assert lines["May"] and lines["May not"]
        assert card.card["books"] == ["Nothing is posted."]
        assert card.card["amounts"] == []
        assert "business_date" not in card.card


@pytest.mark.postgres_only("roles and grants")
def test_may_and_may_not_come_from_the_role(engine):
    expect = {
        "viewer": ("Look things up", "Prepare or approve cards, undo, add people, change settings"),
        "bookkeeper": ("Prepare cards, and look things up", "Approve, undo, add people, change settings"),
        "manager": ("Prepare and approve cards, undo, close periods, export, and look things up",
                    "Add people, change settings"),
        "owner": ("Everything: prepare and approve cards, undo, add people, change settings",
                  "Nothing is blocked"),
    }
    for role, (may, may_not) in expect.items():
        card = propose(engine, f"May_{role}", role)
        lines = dict(card.card["lines"])
        assert lines["May"] == may
        assert lines["May not"] == may_not


@pytest.mark.postgres_only("roles and grants")
def test_direct_add_person_validates_name_and_role(engine):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        with pytest.raises(Refusal) as exc:
            admin.add_person(conn, "   ", "viewer", cid)
        assert exc.value.code == "invalid_field"
        with pytest.raises(Refusal) as exc:
            admin.add_person(conn, "Zed", "admin", cid)
        assert exc.value.code == "invalid_field"


@pytest.mark.postgres_only("roles and grants")
def test_duplicate_check_ignores_case_and_spaces(engine):
    card = propose(engine, "Priya", "bookkeeper")
    out = approvals.approve(engine, card.approval_id, card.digest, principal=fresh(engine, owner(engine)))
    assert out.status == "committed"
    with pytest.raises(Refusal) as exc:
        propose(engine, "  PRIYA  ", "viewer")
    assert exc.value.code == "principal_exists"
