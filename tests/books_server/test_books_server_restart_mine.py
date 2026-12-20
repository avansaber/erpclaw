"""After a restart, a person still sees their own waiting cards in "mine".

Books-server level: the owner's own owner-only card survives a restart in
"mine" and posts with the owner's Yes, while a manager who holds
manage_secrets sees no owner-only card in "others" before or after the
restart. A bookkeeper's own invoice card that another person must approve
stays in her "mine" with approvable false and no Yes, the page shows the
"another person must approve it" line, her Yes is refused and saves nothing,
and another approver still sees it in "others".

The restart here is a second built server on the same books: a fresh empty
card store over the same engine, which is all a restart keeps.
"""
from __future__ import annotations

import asyncio
import json

from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import plugins
from erpclaw_email import tables as email_tables
from test_books_server_helpers import (
    build_open,
    changed,
    meta,
    picture,
    pictures,
    tool_payload,
)
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
ARGS = {"from_address": "books@example.test", "display_name": "Company Books",
        "smtp_host": "smtp.example.test", "port": 587, "security": "starttls",
        "username": "books", "reply_to": "reply@example.test"}


def _email_on(engine) -> None:
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")


def _add_person(engine, name, rights) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(rights), [cid])
    return door.person(engine, name)


def _sender_rows(engine) -> list:
    with engine.connect() as conn:
        return conn.execute(select(email_tables.email_sender)).all()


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
    return cookies


async def _waiting(app, cookies):
    status, _, payload = await _call(app, "GET", "/api/waiting", None, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


@pytest.mark.postgres_only("roles and grants")
def test_owner_sender_card_survives_a_restart_and_posts(engine):
    async def scenario():
        _email_on(engine)
        owner = door.person(engine)
        manager = _add_person(
            engine, "Priya", list(administration.ROLES["manager"]) + ["manage_secrets"])
        first = build_open(engine, owner, open_page=False)
        async with Client(first.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "update_email_sender", dict(ARGS), meta=meta("s-sender")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "you"
        boss_cookies = await _sign_in(first.app, engine, "owner")
        assert len((await _waiting(first.app, boss_cookies))["mine"]) == 1
        # Before the restart Priya sees no owner-only card in "others".
        mgr_cookies = await _sign_in(first.app, engine, "Priya")
        before = await _waiting(first.app, mgr_cookies)
        assert [c for c in before["others"] if c.get("action") == "update_email_sender"] == []

        second = build_open(engine, owner, open_page=False)
        assert len(second.store) == 0
        cookies = await _sign_in(second.app, engine, "owner")
        data = await _waiting(second.app, cookies)
        assert len(data["mine"]) == 1
        mine = data["mine"][0]
        assert mine["action"] == "update_email_sender"
        assert mine["approvable"] is True
        assert mine["prepared_by"] == "owner"
        token = mine["link"][len("/a/"):]
        status, _, payload = await _call(second.app, "GET", mine["link"], None, cookies)
        assert status == 200
        assert 'id="yes"' in payload.decode()
        status, _, payload = await _call(
            second.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": cookies["erpclaw_csrf"], "version": mine["version"]}, cookies)
        assert status == 200, payload.decode()
        assert json.loads(payload.decode())["state"] == "posted"
        assert len(_sender_rows(engine)) == 1
        blob = json.dumps(data) + payload.decode()
        assert "card_id" not in blob and "digest" not in blob

        # After the restart Priya still sees no owner-only card in "others".
        mgr2 = await _sign_in(second.app, engine, "Priya")
        after = await _waiting(second.app, mgr2)
        assert [c for c in after["others"] if c.get("action") == "update_email_sender"] == []
        assert manager["name"] == "Priya"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_bookkeeper_invoice_stays_in_mine_with_no_yes_after_a_restart(engine):
    async def scenario():
        priya = _add_person(engine, "Priya", ("view", "draft"))
        first = build_open(engine, priya, open_page=False)
        async with Client(first.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-priya")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"

        second = build_open(engine, priya, open_page=False)
        assert len(second.store) == 0
        cookies = await _sign_in(second.app, engine, "Priya")
        data = await _waiting(second.app, cookies)
        assert len(data["mine"]) == 1
        mine = data["mine"][0]
        assert mine["approvable"] is False
        assert mine["prepared_by"] == "Priya"
        assert data["others"] == []
        token = mine["link"][len("/a/"):]

        status, _, payload = await _call(second.app, "GET", mine["link"], None, cookies)
        assert status == 200
        page = payload.decode()
        assert "another person must approve it" in page
        assert 'id="yes"' not in page

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(
                second.app, "POST", f"/api/cards/{token}/yes",
                {"csrf": cookies["erpclaw_csrf"], "version": mine["version"]}, cookies)
            assert status == 200, payload.decode()
            answered = json.loads(payload.decode())
            assert answered["state"] == "refused"
            after = picture(pic)
        assert "ledger_entry" not in changed(before, after)

        blob = json.dumps(data) + page + json.dumps(answered)
        assert "card_id" not in blob and "digest" not in blob

        # Another person who may approve it still sees it in "others".
        boss = await _sign_in(second.app, engine, "owner")
        others = (await _waiting(second.app, boss))["others"]
        assert [c["prepared_by"] for c in others] == ["Priya"]
        assert others[0]["approvable"] is True

    asyncio.run(scenario())
