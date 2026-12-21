"""The company read: the handshake on real books names no company, and one
read tool answers the name, currency, books date and profile once the
hosted route's consent stands."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))

import pytest
from mcp import Client
from sqlalchemy import delete

from erpclaw_books_server import text as text_mod
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core import db
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from test_books_server_helpers import build_open, meta, tool_payload

ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"


def _unmark(engine):
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    assert door.books_marked(engine) is False


def _route_meta(session_id: str, route: str) -> dict:
    out = dict(meta(session_id))
    out["erpclaw/route"] = route
    out["erpclaw/endpoint"] = "models.example.test:443"
    return out


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


def test_handshake_on_real_books_names_no_company(real_books):
    said = text_mod.build(real_books)
    assert "Stark Manufacturing" not in said
    assert "USD" not in said


def test_company_read_answers_name_currency_and_date(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")
    with engine.begin() as conn:
        conn.execute(m.company.update().values(name="Acme"))
    owner = door.person(engine)
    out = door.act(engine, "get_company_profile", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["name"] == "Acme"
    assert out["data"]["currency"] == "USD"
    assert out["data"]["today"] == "2026-12-15"
    assert "Acme" in out["text"] and "USD" in out["text"] and "2026-12-15" in out["text"]


def test_company_read_without_consent_is_refused(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_company_profile", {}, meta=_route_meta("s-company", ANTHROPIC_ROUTE)))
        assert out["kind"] == "card_waits", out
        assert out["action"] == "consent_hosted_model", out
        assert "Stark Manufacturing" not in json.dumps(out)

    asyncio.run(scenario())


def test_company_read_after_profile_change(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile", {"phone": "+1-555-0100"})
    out = door.act(engine, "get_company_profile", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["phone"] == "+1-555-0100"
    assert "+1-555-0100" in out["text"]
