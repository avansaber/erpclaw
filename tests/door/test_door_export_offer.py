"""export_books is offered only to a person who holds export.

Fails on main, passes after the fix:
- door.tools offers export_books to the owner and to a manager (both hold
  export).
- A viewer and a bookkeeper are not offered it: on main the door offers every
  read to anyone with view, so they see a tool that always refuses them.
- The check is the export right, not a role name: a non-owner holding view
  and export is offered it.
- The export's own check stays as it is: a direct call without export still
  refuses forbidden with "You may not export this company's data."
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
import pytest

NAME = "export_books"
REFUSAL_TEXT = "You may not export this company's data."


def _add(engine, name, rights):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


@pytest.mark.postgres_only("roles and grants")
def test_owner_and_manager_are_offered_export_books(engine):
    owner = door.person(engine)
    assert NAME in _offered(engine, owner)
    manager = _add(engine, "Priya", administration.ROLES["manager"])
    assert NAME in _offered(engine, manager)


@pytest.mark.postgres_only("roles and grants")
def test_viewer_is_not_offered_export_books(engine):
    viewer = _add(engine, "Theo", administration.ROLES["viewer"])
    assert NAME not in _offered(engine, viewer)


@pytest.mark.postgres_only("roles and grants")
def test_bookkeeper_is_not_offered_export_books(engine):
    keeper = _add(engine, "Bella", administration.ROLES["bookkeeper"])
    assert NAME not in _offered(engine, keeper)


@pytest.mark.postgres_only("roles and grants")
def test_a_non_owner_with_the_right_is_offered(engine):
    clerk = _add(engine, "Sam", ["view", "export"])
    assert NAME in _offered(engine, clerk)


@pytest.mark.postgres_only("roles and grants")
def test_direct_call_without_export_still_refuses_forbidden(engine):
    viewer = _add(engine, "Theo", administration.ROLES["viewer"])
    refused = door.act(engine, NAME, {}, viewer)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "forbidden"
    assert refused["text"] == REFUSAL_TEXT
