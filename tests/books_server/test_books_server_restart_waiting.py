"""After a restart of the books server, a person still finds their own waiting cards.

The card store lives in memory only, so a restart empties it and the old
page link gives 404. The waiting page must still list the person's own
waiting cards, rebuilt from the approvals the engine keeps, with fresh
links the preparer can open and answer until the cards expire. Rule 4
holds: no card id, digest, session secret or sign-in code on the wire.

The restart here is a second built server on the same books: a fresh
empty card store over the same engine, which is all a restart keeps.

Fails on main (``mine`` is empty after the restart); passes after the fix.
"""
from __future__ import annotations

import asyncio
import json
import re

from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (
    build_open,
    latest_approval,
    meta,
    pictures,
    tool_payload,
)
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
APPROVER_RIGHTS = ("view", "draft", "approve", "post")
TOKEN_RE = r"[A-Za-z0-9_-]{43}"


def _add_person(engine, name, rights) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


async def _call(app, method, path, body=None, cookies=None):
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"),
               (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    set_cookies = [value.decode() for key, value in next(
        item.get("headers", []) for item in messages
        if item["type"] == "http.response.start") if key.decode().lower() == "set-cookie"]
    return status, set_cookies, payload


async def _sign_in(app, engine, name):
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", {"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        key, value = line.split(";", 1)[0].strip().split("=", 1)
        cookies[key] = value.strip('"')
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies, code


async def _waiting(app, cookies):
    status, _, payload = await _call(app, "GET", "/api/waiting", None, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


@pytest.mark.postgres_only("roles and grants")
def test_own_waiting_card_survives_a_restart_with_a_fresh_link(engine):
    async def scenario():
        ana = _add_person(engine, "Ana", APPROVER_RIGHTS)
        owner = door.person(engine)
        first = build_open(engine, ana, open_page=False)
        async with Client(first.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-restart")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "you"
            old_token = out["link"].rsplit("/a/", 1)[1]
            assert re.fullmatch(TOKEN_RE, old_token)
        with pictures() as pic:
            card_id, digest = latest_approval(pic)

        cookies, _ = await _sign_in(first.app, engine, "Ana")
        before = await _waiting(first.app, cookies)
        assert len(before["mine"]) == 1
        assert before["mine"][0]["link"] == f"/a/{old_token}"

        # The restart: the same books, an empty card store.
        second = build_open(engine, ana, open_page=False)
        assert len(second.store) == 0

        cookies, code = await _sign_in(second.app, engine, "Ana")
        status, _, _ = await _call(second.app, "GET", f"/a/{old_token}", None, cookies)
        assert status == 404

        data = await _waiting(second.app, cookies)
        assert len(data["mine"]) == 1
        mine = data["mine"][0]
        assert mine["state"] == "waits"
        assert mine["prepared_by"] == "Ana"
        assert mine["approvable"] is True
        assert mine["link"].startswith("/a/")
        token = mine["link"][len("/a/"):]
        assert re.fullmatch(TOKEN_RE, token)

        # A second load mints nothing new and lists the card once.
        again = await _waiting(second.app, cookies)
        assert [c["link"] for c in again["mine"]] == [mine["link"]]

        status, _, payload = await _call(second.app, "GET", mine["link"], None, cookies)
        assert status == 200
        assert "Yes, go ahead" in payload.decode()
        status, _, payload = await _call(
            second.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": cookies["erpclaw_csrf"], "version": mine["version"]}, cookies)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted"
        assert (answered["prepared_by"], answered["approved_by"]) == ("Ana", "Ana")
        assert answered["data"]["total"] == "56.00"

        blob = json.dumps(data) + json.dumps(again) + json.dumps(answered) + payload.decode()
        assert "card_id" not in blob and "digest" not in blob
        assert card_id not in blob and digest not in blob
        assert cookies["erpclaw_session"] not in blob and code not in blob

        # The owner, another approver, still sees the card while it waits.
        # (Checked on a fresh card: the first one already posted.)
        door.act(engine, "create_invoice", dict(INVOICE), ana)
        boss, _ = await _sign_in(second.app, engine, "owner")
        others = (await _waiting(second.app, boss))["others"]
        assert [c["prepared_by"] for c in others] == ["Ana"]
        assert others[0]["approvable"] is True

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_own_card_that_needs_another_approver_stays_in_mine_with_no_yes_after_a_restart(engine):
    """A bookkeeper's own card waits for another person: after a restart it
    stays in her "mine" with approvable false and no Yes."""

    async def scenario():
        priya = _add_person(engine, "Priya", ("view", "draft"))
        first = build_open(engine, priya, open_page=False)
        async with Client(first.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-priya")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
        cookies, _ = await _sign_in(first.app, engine, "Priya")
        assert len((await _waiting(first.app, cookies))["mine"]) == 1

        second = build_open(engine, priya, open_page=False)
        cookies, _ = await _sign_in(second.app, engine, "Priya")
        data = await _waiting(second.app, cookies)
        assert len(data["mine"]) == 1
        assert data["mine"][0]["approvable"] is False
        assert data["others"] == []

    asyncio.run(scenario())
