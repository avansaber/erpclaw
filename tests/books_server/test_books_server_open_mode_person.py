"""The open page answers a card of the waiting list as the person of that list."""
from __future__ import annotations

import asyncio
import json

from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (
    asgi,
    asgi_json,
    build_open,
    changed,
    meta,
    newest_card,
    picture,
    pictures,
    tool_payload,
)
import pytest

PRIYA_INVOICE = {
    "customer": "Initech",
    "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}],
}
INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _make_persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Priya", ["view", "draft"], [cid])
        administration.add_principal(conn, "Ana", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "Bo", ["view"], [cid])
    return {
        "owner": door.person(engine),
        "Priya": door.person(engine, "Priya"),
        "Ana": door.person(engine, "Ana"),
        "Bo": door.person(engine, "Bo"),
    }


async def _call(app, method, path, body=None, cookies=None):
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    hdrs = [(b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode())]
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
    headers = []
    for item in messages:
        if item["type"] == "http.response.start":
            headers = item.get("headers", [])
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status, headers, payload


def _cookies(set_cookies):
    out: dict[str, str] = {}
    for line in set_cookies:
        first = line.split(";", 1)[0].strip()
        if "=" in first:
            name, value = first.split("=", 1)
            out[name] = value.strip('"')
    return out


@pytest.mark.postgres_only("roles and grants")
def test_open_mode_owner_approves_bookkeeper_card(engine):
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=True)
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "create_invoice", dict(PRIYA_INVOICE), meta=meta("s-open-owner"))
            out = tool_payload(result)
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
            stored_token = newest_card(built, "s-open-owner").page_token
            assert newest_card(built, "s-open-owner").card["approvable"] is False
        status, _, payload = await _call(built.app, "GET", "/api/waiting", cookies=cookies)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["others"]) == 1
        other = data["others"][0]
        assert other["prepared_by"] == "Priya"
        assert other["approvable"] is True
        assert other["link"].startswith("/a/")
        token = other["link"][len("/a/"):]
        assert token == stored_token
        status, shown = await asgi_json(built.app, "GET", f"/api/cards/{token}")
        assert status == 200
        assert shown["approvable"] is True
        assert shown["prepared_by"] == "Priya"
        status, page = await asgi(built.app, "GET", f"/a/{token}")
        assert status == 200
        assert "card_id" not in page.decode() and "digest" not in page.decode()
        with pictures() as pic:
            before = picture(pic)
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                               {"version": shown["version"]})
            assert status == 200
            assert answered["state"] == "posted"
            assert answered["prepared_by"] == "Priya"
            assert answered["approved_by"] == "owner"
            assert answered["data"]["total"] == "360.00"
            assert answered["data"]["number"].startswith("INV-2026-")
            after = picture(pic)
            assert "ledger_entry" in changed(before, after)
        blob = json.dumps(answered)
        assert "card_id" not in blob and "digest" not in blob

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_open_mode_without_approve_right_sees_false_and_posts_nothing(engine):
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=True)
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "create_invoice", dict(PRIYA_INVOICE), meta=meta("s-open-noright"))
            out = tool_payload(result)
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
            token = newest_card(built, "s-open-noright").page_token
        with engine.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            administration.revoke(conn, "owner", ["approve", "post"], cid)
        status, _, payload = await _call(built.app, "GET", "/api/waiting", cookies=cookies)
        assert status == 200
        assert json.loads(payload.decode())["others"] == []
        status, shown = await asgi_json(built.app, "GET", f"/api/cards/{token}")
        assert status == 200
        assert shown["approvable"] is False
        status, page = await asgi(built.app, "GET", f"/a/{token}")
        assert status == 200
        assert "Yes, go ahead" not in page.decode()
        with pictures() as pic:
            before = picture(pic)
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                               {"version": shown["version"]})
            assert status == 200
            assert answered["state"] == "refused"
            after = picture(pic)
            assert "ledger_entry" not in changed(before, after)

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_sign_in_mode_still_refuses_without_right(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-signin"))
            out = tool_payload(result)
            token = out["link"].rsplit("/a/", 1)[1]

        def _mint(name):
            with engine.begin() as conn:
                return administration.mint_sign_in_code(conn, name, "owner")

        async def _sign_in(name):
            code = _mint(name)
            status, headers, payload = await _call(
                built.app, "POST", "/api/sign-in", {"name": name, "code": code})
            assert status == 200, payload.decode()
            set_cookies = [v.decode() for k, v in headers if k.decode().lower() == "set-cookie"]
            cookies = _cookies(set_cookies)
            assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
            return cookies, code

        cookies_bo, _ = await _sign_in("Bo")
        csrf_bo = cookies_bo["erpclaw_csrf"]
        status, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies_bo)
        assert status == 200
        assert json.loads(payload.decode())["approvable"] is False
        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                {"csrf": csrf_bo, "version": newest_card(built, "s-signin").version}, cookies_bo)
            assert status == 200
            answered = json.loads(payload.decode())
            assert answered["state"] == "refused"
            after = picture(pic)
            assert "ledger_entry" not in changed(before, after)

    asyncio.run(scenario())
