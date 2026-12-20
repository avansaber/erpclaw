"""Through the tool server and the waiting page, the group rule holds."""
from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))

from mcp import Client

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.contracts import ApprovalNeeds
from test_books_server_helpers import build_open, meta, tool_payload

from service_plugins import install
from standin import NEXT, PLANTED, reset
from test_plugins import plug


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Leader", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "Member", ["view", "draft", "approve", "post"], [cid])
    return {name: door.person(engine, name) for name in ("Leader", "Member", "owner")}


def _install_group(engine, monkeypatch):
    reset()
    install(monkeypatch, engine, plug("plantedmoney", contracts=[PLANTED]))


def _needs_group(leader_id: str) -> ApprovalNeeds:
    return ApprovalNeeds(approvers=(leader_id,), waits_for="Leader (planted)")


async def _call(app, method, path, body=None, cookies=None):
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items() if v is not None)
        if cookie_str:
            hdrs.append((b"cookie", cookie_str.encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": hdrs, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    resp_headers = next((item.get("headers", []) for item in messages
                         if item["type"] == "http.response.start"), [])
    payload = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    cookies_out: dict = {}
    for key, value in resp_headers:
        if key.decode().lower() == "set-cookie":
            first = value.decode().split(";", 1)[0].strip()
            if "=" in first:
                name, val = first.split("=", 1)
                cookies_out[name] = val.strip('"')
    return status, payload, cookies_out


async def _sign_in(app, engine, name: str):
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, payload, cookies = await _call(app, "POST", "/api/sign-in", {"name": name, "code": code})
    assert status == 200, payload.decode()
    assert "erpclaw_session" in cookies
    return cookies


@pytest.mark.postgres_only("roles and grants")
def test_tool_server_names_another_or_you(engine, monkeypatch):
    async def scenario():
        persons = _persons(engine)
        _install_group(engine, monkeypatch)
        leader, member = persons["Leader"], persons["Member"]
        NEXT["needs"] = _needs_group(leader["id"])
        built_member = build_open(engine, member)
        async with Client(built_member.mcp_server, mode="legacy") as client:
            result = await client.call_tool("planted_money", {"note": "tool-member"}, meta=meta("s-tool-member"))
            out = tool_payload(result)
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person", out
            assert "link" not in out
        NEXT["needs"] = _needs_group(leader["id"])
        built_leader = build_open(engine, leader)
        async with Client(built_leader.mcp_server, mode="legacy") as client:
            result = await client.call_tool("planted_money", {"note": "tool-leader"}, meta=meta("s-tool-leader"))
            out = tool_payload(result)
            assert out["kind"] == "card_waits" and out["waits_for"] == "you", out
            assert "link" in out

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_waiting_page_lists_mine_and_others(engine, monkeypatch):
    async def scenario():
        persons = _persons(engine)
        _install_group(engine, monkeypatch)
        leader, member = persons["Leader"], persons["Member"]
        NEXT["needs"] = _needs_group(leader["id"])
        made = door.act(engine, "planted_money", {"note": "page"}, member)
        assert made["kind"] == "card"
        assert made["approvable"] is False
        mine_direct = [c for c in door.own_waiting(engine, member) if c["card_id"] == made["card_id"]]
        assert len(mine_direct) == 1 and mine_direct[0]["approvable"] is False
        built_leader = build_open(engine, leader, open_page=False)
        cookies_leader = await _sign_in(built_leader.app, engine, "Leader")
        status, payload, _ = await _call(built_leader.app, "GET", "/api/waiting", None, cookies_leader)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["others"]) == 1 and data["mine"] == []
        assert data["others"][0]["prepared_by"] == "Member"
        built_member = build_open(engine, member, open_page=False)
        cookies_member = await _sign_in(built_member.app, engine, "Member")
        status, payload, _ = await _call(built_member.app, "GET", "/api/waiting", None, cookies_member)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["mine"]) == 1 and data["others"] == []
        assert data["mine"][0]["approvable"] is False
        blob = json.dumps(data)
        assert leader["id"] not in blob and member["id"] not in blob

    asyncio.run(scenario())
