"""The text of the books server names the role of the person who connects, and on file books says that the
edition has one person only. The text is made for each connection."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server import text
from erpclaw_core import administration, dialect, door
from erpclaw_core import models as m

sys.path.insert(0, str(Path(__file__).parent.parent / "books_server"))
from test_books_server_helpers import build_open  # noqa: E402


def _person(engine, name: str, rights: list[str]) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if dialect.is_sqlite(engine):  # file books refuse a second person at creation: seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in rights:
                conn.execute(m.principal_grant.insert().values(principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, rights, [cid])
    return door.person(engine, name)


def _heard(engine, person: dict) -> str:
    async def scenario():
        built = build_open(engine, person, loader=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            return client.instructions

    return asyncio.run(scenario())


def test_the_text_names_the_role_of_each_person_who_connects(engine):
    priya = _person(engine, "Priya", ["view", "draft"])
    heard = _heard(engine, priya)
    assert "Priya, who holds the role bookkeeper" in heard
    assert administration.ROLE_SENTENCE["bookkeeper"] in heard
    assert "do not say that the program has no tool for it" in heard
    assert "who holds the role viewer" not in heard
    heard_owner = _heard(engine, door.person(engine))
    assert "who holds the role owner" in heard_owner
    assert "bookkeeper" not in heard_owner.replace(administration.ROLE_WORDS, "")


def test_the_text_says_that_the_file_edition_has_one_person(engine):
    heard = _heard(engine, door.person(engine))
    assert (text.ONE_PERSON in heard) == dialect.is_sqlite(engine)
