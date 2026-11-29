"""Through the open page: a Yes on a ``lock_periods`` card posts it.

Before the fix the commit ran as "open mode" and the lock refused
``no_principal``; now the page's Yes approves as the owner, the periods
lock, and the approval's audit row says "open mode" with the mark in its
own field of its detail.
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from erpclaw_books_server import cards
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import door
from erpclaw_core import models as m
from test_books_server_helpers import asgi_full, build_open

TOKEN = "7" * 43
LOOPBACK = "127.0.0.1:8001"


def _cookie(token: str = TOKEN) -> list:
    return [(b"cookie", f"{OPEN_TOKEN_COOKIE}={token}".encode())]


def _host(value: str = LOOPBACK) -> list:
    return [(b"host", value.encode("latin-1"))]


def test_open_page_yes_posts_a_period_lock(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_token=TOKEN)
        card = door.act(engine, "lock_periods", {"through": "2025-12-31"}, owner)
        assert card["kind"] == "card", card
        stored = cards.ensure_card(built.store, card, cards.normalize_valid_for(600))
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{stored.page_token}", headers=_host() + _cookie())
        assert status == 200
        version = json.loads(payload)["version"]
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{stored.page_token}/yes", {"version": version},
            headers=_host() + _cookie())
        assert status == 200
        answered = json.loads(payload)
        assert answered["state"] == "posted"
        assert answered["approved_by"] == "owner"
        with engine.connect() as conn:
            fy2025 = conn.execute(select(m.fiscal_year.c.id).where(
                m.fiscal_year.c.label == 2025)).scalar_one()
            statuses = set(conn.execute(select(m.fiscal_period.c.status).where(
                m.fiscal_period.c.fiscal_year_id == fy2025)).scalars())
            assert statuses == {"locked"}
            rows = list(conn.execute(select(
                m.audit_log.c.actor, m.audit_log.c.action, m.audit_log.c.detail).where(
                m.audit_log.c.approval_id == card["card_id"])).all())
        assert len(rows) == 1
        assert rows[0].action == "commit:lock_periods"
        assert rows[0].actor == "owner"
        assert json.loads(rows[0].detail)["open_mode"] == "open mode"

    asyncio.run(scenario())
