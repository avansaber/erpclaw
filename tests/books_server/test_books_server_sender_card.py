"""A sender card that only the owner may prepare is shown not approvable, with the reason.

The commit of `update_email_sender` refuses a card that the owner did not both
prepare and approve (erpclaw_email.settings). So a sender card that a person
other than the owner prepared is not approvable for the owner: the card page
shows no answers, the waiting page does not offer it, and the card's own
warning says why. The owner's own sender card stays approvable and commits.
The commit's refusal itself is unchanged.

A manager cannot prepare such a card at all (the door refuses the call
at propose); the page and waiting rules below still hold for cards a person
with every right prepared.
"""
from __future__ import annotations

import asyncio
import html
import json

from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door, models as m, plugins
from erpclaw_email import tables as email_tables
from erpclaw_email.settings import ONLY_OWNER
from test_books_server_helpers import build_open, meta, newest_card, tool_payload
import pytest

ARGS = {"from_address": "books@example.test", "display_name": "Company Books",
        "smtp_host": "smtp.example.test", "port": 587, "security": "starttls",
        "username": "books", "reply_to": "reply@example.test"}
MANAGER_RIGHTS = ["view", "draft", "approve", "post", "reverse", "close_period", "export"]
COMMIT_REFUSAL = "Only the owner may change email sender settings."


def _email_on(engine) -> None:
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")


def _add_person(engine, name, rights) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, ["view"], [cid])
        administration.grant(conn, name, list(rights), cid)
    return door.person(engine, name)


def _sender_rows(engine) -> list:
    with engine.connect() as conn:
        return conn.execute(select(email_tables.email_sender)).all()


async def _call(app, method, path, *, body=None, cookies=None):
    """One HTTP request with a JSON body to the web program."""
    raw = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "client": ("testclient", 50000), "server": ("testserver", 80)}
    messages: list = []

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    set_cookies = [value.decode() for key, value in start.get("headers", [])
                   if key.decode().lower() == "set-cookie"]
    return start["status"], set_cookies, payload


async def _sign_in(app, engine, name) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, set_cookies, payload = await _call(app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        key, value = line.split(";", 1)[0].strip().split("=", 1)
        cookies[key] = value.strip('"')
    return cookies


async def _json(app, path, cookies=None) -> dict:
    status, _, payload = await _call(app, "GET", path, cookies=cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


async def _html(app, path, cookies=None) -> str:
    status, _, payload = await _call(app, "GET", path, cookies=cookies)
    assert status == 200, payload.decode()
    return payload.decode()


async def _prepare(built, session) -> str:
    """The built server's person asks for the sender card; its page token."""
    async with Client(built.mcp_server, mode="legacy") as client:
        out = tool_payload(await client.call_tool("update_email_sender", dict(ARGS), meta=meta(session)))
    assert out["kind"] == "card_waits", out
    return newest_card(built, session).page_token


def _assert_not_approvable_with_reason(shown: dict) -> None:
    assert shown["state"] == "waits"
    assert shown["approvable"] is False
    assert ONLY_OWNER in shown["warnings"]


@pytest.mark.postgres_only("roles and grants")
def test_a_sender_call_by_a_manager_is_refused_and_stores_no_card(engine):
    """A manager cannot prepare a sender card at all; the call is refused at propose."""
    async def scenario():
        _email_on(engine)
        _add_person(engine, "Priya", MANAGER_RIGHTS)
        built = build_open(engine, door.person(engine, "Priya"), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool("update_email_sender", dict(ARGS),
                                                       meta=meta("s-priya")))
        assert out["kind"] == "refusal", out
        assert out["code"] == "owner_only"
        assert out["text"] == COMMIT_REFUSAL
        with engine.connect() as conn:
            assert conn.execute(select(m.approval).where(
                m.approval.c.contract == "update_email_sender")).all() == []
        assert _sender_rows(engine) == []

    asyncio.run(scenario())


def test_the_owners_own_sender_card_is_approvable_and_commits(engine):
    async def scenario():
        _email_on(engine)
        built = build_open(engine, door.person(engine), open_page=False, link_request="off")
        token = await _prepare(built, "s-owner")
        boss = await _sign_in(built.app, engine, "owner")
        shown = await _json(built.app, f"/api/cards/{token}", boss)
        assert shown["state"] == "waits" and shown["prepared_by"] == "owner"
        assert shown["approvable"] is True
        assert ONLY_OWNER in shown["warnings"]  # every sender card says who may approve it
        page = await _html(built.app, f"/a/{token}", boss)
        assert 'id="yes"' in page
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes", cookies=boss,
                                         body={"csrf": boss["erpclaw_csrf"], "version": shown["version"]})
        assert status == 200, payload.decode()
        assert json.loads(payload.decode())["state"] == "posted"
        assert len(_sender_rows(engine)) == 1

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_a_sender_card_of_a_person_with_every_right_is_not_approvable(engine):
    """Rights alone do not make a sender card approvable: the preparer must be the owner."""
    async def scenario():
        _email_on(engine)
        _add_person(engine, "Ana", list(m.PERMISSIONS))
        built = build_open(engine, door.person(engine, "Ana"), open_page=False, link_request="off")
        token = await _prepare(built, "s-ana")
        for name in ("Ana", "owner"):
            cookies = await _sign_in(built.app, engine, name)
            _assert_not_approvable_with_reason(await _json(built.app, f"/api/cards/{token}", cookies))
            page = await _html(built.app, f"/a/{token}", cookies)
            assert 'id="yes"' not in page and html.escape(ONLY_OWNER) in page

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_the_open_page_refuses_a_manager_and_serves_the_owner(engine):
    """On the open page the owner answers: a manager's sender call is refused, the owner's card is approvable."""
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        _email_on(engine)
        _add_person(engine, "Priya", MANAGER_RIGHTS)
        built = build_open(engine, door.person(engine, "Priya"))
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool("update_email_sender", dict(ARGS),
                                                       meta=meta("s-open-priya")))
        assert out["kind"] == "refusal" and out["code"] == "owner_only", out
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        assert [c for c in (await _json(built.app, "/api/waiting", cookies))["others"]
                if c.get("action") == "update_email_sender"] == []
        own = build_open(engine, door.person(engine), link_request="off")
        token = await _prepare(own, "s-open-owner")
        own_cookies = {OPEN_TOKEN_COOKIE: own.settings.open_token}
        assert (await _json(own.app, f"/api/cards/{token}", own_cookies))["approvable"] is True

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_the_waiting_list_still_offers_other_cards_a_person_prepared(engine):
    """Only owner-only cards leave the owner's waiting list; the person's invoice card stays."""
    _email_on(engine)
    ana = _add_person(engine, "Ana", list(m.PERMISSIONS))
    owner = door.person(engine)
    sender = door.act(engine, "update_email_sender", dict(ARGS), ana)
    invoice = door.act(engine, "create_invoice",
                       {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]},
                       ana)
    assert sender["kind"] == "card" and invoice["kind"] == "card"
    listed = [c["action"] for c in door.waiting(engine, owner)]
    assert listed == ["create_invoice"]
    assert all(c["approvable"] for c in door.waiting(engine, owner))
    # A manager without the secrets right prepares nothing at all.
    _add_person(engine, "Priya", MANAGER_RIGHTS)
    refused = door.act(engine, "update_email_sender", dict(ARGS), door.person(engine, "Priya"))
    assert (refused["kind"], refused["code"]) == ("refusal", "owner_only")

