"""The fallback handshake text is checked whole before it is used.

When the built handshake text trips the key check, the server falls back to the withheld line
with the standing tool text. That fallback is checked as a whole: if the standing text itself
holds a key-shaped value, only the withheld line is sent. The sample keys are made at run time
from their prefixes and random characters, so no key-shaped value is written in a file.
"""
from __future__ import annotations

import asyncio
import secrets

from mcp import Client
from sqlalchemy import update

from erpclaw_books_server import text as books_text
from erpclaw_core import credentials, door
from erpclaw_core import models as m
from test_books_server_helpers import build_open

ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"


def _sample(prefix: str) -> str:
    return prefix + "".join(secrets.choice(ALNUM) for _ in range(24))


def test_the_fallback_handshake_text_is_checked_whole(engine, monkeypatch):
    in_company = _sample("sk_live_")
    in_tools = _sample("rk_test_")
    in_loader = _sample("sk-or-v1-")
    owner = door.person(engine)
    with engine.begin() as conn:
        conn.execute(update(m.company).values(name=f"Legacy company {in_company}"))
    monkeypatch.setattr(books_text, "TOOLS", books_text.TOOLS + " " + in_tools)
    monkeypatch.setattr(books_text, "LOADER", books_text.LOADER + " " + in_loader)

    async def scenario():
        built = build_open(engine, owner, open_page=False, loader=True)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert client.instructions == credentials.WITHHELD
            for sample in (in_company, in_tools, in_loader):
                assert sample not in client.instructions

    asyncio.run(scenario())
