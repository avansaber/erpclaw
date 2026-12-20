"""A page that shows an old card cannot approve the fresh card.

Two pages show one card. The books change, and a Yes on one page gives a
fresh card under the same page token. The other page still shows the old
card. Its Yes must not post the fresh card: the server answers with the
fresh card, and the person answers again. The same holds for the Yes form
of the waiting page, for the person's own cards and for the cards of others.

Each test sends a Yes exactly as the page sends it: the fields that the page
puts into its Yes request are read from the HTML that the server served.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import json
import re
from urllib.parse import urlencode

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server.cards import WAITS, utcnow
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, approval_status, build_open, changed,
                                       latest_approval, meta, newest_card, picture,
                                       pictures, tool_payload)
import pytest

APPROVER_RIGHTS = ("view", "draft", "approve", "post")
PREPARER_RIGHTS = ("view", "draft")


def _make_persons(engine) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        for name, rights in (("Ana", APPROVER_RIGHTS), ("Mo", APPROVER_RIGHTS),
                             ("Priya", PREPARER_RIGHTS)):
            administration.add_principal(conn, name, ["view"], [cid])
            administration.grant(conn, name, list(rights), cid)
    return {name: door.person(engine, name) for name in ("owner", "Ana", "Mo", "Priya")}


async def _call(app, method, path, *, body=None, form=None, cookies=None):
    """One HTTP request to the web program: a JSON body or a form body."""
    if form is not None:
        raw = urlencode(form).encode()
        kind = b"application/x-www-form-urlencoded"
    else:
        raw = b"" if body is None else json.dumps(body).encode()
        kind = b"application/json"
    headers = [(b"content-type", kind), (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "client": ("testclient", 50000),
             "server": ("testserver", 80)}
    messages: list = []

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    set_cookies = [value.decode() for key, value in start.get("headers", [])
                   if key.decode().lower() == "set-cookie"]
    return start["status"], set_cookies, payload


async def _sign_in(app, engine, name) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        first = line.split(";", 1)[0].strip()
        key, value = first.split("=", 1)
        cookies[key] = value.strip('"')
    return cookies


async def _page(app, path, cookies=None) -> str:
    status, _, payload = await _call(app, "GET", path, cookies=cookies)
    assert status == 200, payload.decode()
    return payload.decode()


def _hidden_value(page: str, element_id: str) -> str | None:
    found = re.search(rf'<input type="hidden" id="{re.escape(element_id)}" value="([^"]*)">',
                      page)
    return html_mod.unescape(found.group(1)) if found else None


def card_page_yes_body(page: str) -> dict:
    """The JSON body that the Yes button of a card page sends, read from the
    page: the forged-request token, and the version of the card when the
    page holds one."""
    assert 'id="yes"' in page, "the page shows no Yes button"
    body: dict = {"csrf": _hidden_value(page, "csrf") or ""}
    version = _hidden_value(page, "version")
    if version is not None:
        body["version"] = int(version)
    return body


def waiting_page_yes_form(page: str, token: str) -> dict:
    """The fields that the Yes form of one card on the waiting page sends."""
    action = re.escape(f'action="/api/cards/{token}/yes"')
    found = re.search(rf'<form method="post" {action}>(.*?)</form>', page, re.DOTALL)
    assert found, "the waiting page shows no Yes form for this card"
    return {html_mod.unescape(name): html_mod.unescape(value) for name, value in
            re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', found.group(1))}


def _rename_copper_wire(engine, owner) -> None:
    """The books change under the waiting card: the item gets a new name."""
    rename = door.act(engine, "change_item",
                      {"item": "Copper Wire", "name": "Copper Wire XL"}, owner)
    assert rename["kind"] == "card"
    assert door.approve(engine, rename["card_id"], rename["digest"], owner)["kind"] == "posted"


async def _priya_card(engine, built, session) -> str:
    """Priya prepares an invoice that waits for another person; its page token."""
    async with Client(built.mcp_server, mode="legacy") as client:
        out = tool_payload(await client.call_tool(
            "create_invoice", dict(INVOICE), meta=meta(session)))
    assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
    return newest_card(built, session).page_token


def _assert_stale_yes_refused(built, token, status, payload, before, after, pic):
    """The stale Yes posted nothing and answered with the fresh card."""
    assert status == 200, payload.decode()
    answered = json.loads(payload.decode())
    assert "ledger_entry" not in changed(before, after), "the old page posted the fresh card"
    assert answered["state"] == "waits"
    assert answered.get("approved_by") is None
    assert "Copper Wire XL" in json.dumps(answered["rows"])
    assert answered["replaces"] is True
    card = built.store.by_token(token, utcnow())
    assert card.state == WAITS and card.outcome is None
    fresh_id, _ = latest_approval(pic)
    assert approval_status(pic, fresh_id) == "pending"
    blob = json.dumps(answered)
    assert "card_id" not in blob and "digest" not in blob
    assert card.card_id not in blob and card.digest not in blob
    return answered


@pytest.mark.postgres_only("roles and grants")
def test_old_card_page_cannot_approve_the_fresh_card(engine):
    """The review's example: two people open one card. The books change. A Yes
    on the first page gives a fresh card. A Yes on the second page, which
    still shows the old card, posts nothing and shows the fresh card."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-page")
        ana = await _sign_in(built.app, engine, "Ana")
        mo = await _sign_in(built.app, engine, "Mo")
        ana_page = await _page(built.app, f"/a/{token}", ana)
        mo_page = await _page(built.app, f"/a/{token}", mo)
        assert "Copper Wire XL" not in mo_page and "Copper Wire" in mo_page

        _rename_copper_wire(engine, persons["owner"])

        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(ana_page), cookies=ana)
        assert status == 200
        fresh = json.loads(payload.decode())
        assert fresh["state"] == "waits" and fresh["replaces"] is True

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                             body=card_page_yes_body(mo_page), cookies=mo)
            after = picture(pic)
            shown = _assert_stale_yes_refused(built, token, status, payload, before, after, pic)
        assert shown["version"] == fresh["version"]

        mo_page = await _page(built.app, f"/a/{token}", mo)
        assert "The books changed. This is the new card." in mo_page
        assert "Copper Wire XL" in mo_page
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(mo_page), cookies=mo)
        assert status == 200
        posted = json.loads(payload.decode())
        assert posted["state"] == "posted" and posted["approved_by"] == "Mo"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_old_waiting_page_cannot_approve_the_fresh_card_of_another(engine):
    """The waiting page lists Priya's card for Ana. Mo answers the card on its
    page after the books changed: a fresh card. Ana's waiting page has not
    reloaded yet: its Yes form posts nothing and gets the fresh card."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-others")
        ana = await _sign_in(built.app, engine, "Ana")
        mo = await _sign_in(built.app, engine, "Mo")
        ana_waiting = await _page(built.app, "/waiting", ana)
        old_form = waiting_page_yes_form(ana_waiting, token)
        mo_page = await _page(built.app, f"/a/{token}", mo)

        _rename_copper_wire(engine, persons["owner"])

        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(mo_page), cookies=mo)
        assert status == 200 and json.loads(payload.decode())["state"] == "waits"

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                             form=old_form, cookies=ana)
            after = picture(pic)
            _assert_stale_yes_refused(built, token, status, payload, before, after, pic)

        ana_waiting = await _page(built.app, "/waiting", ana)
        assert "Copper Wire XL" in ana_waiting
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         form=waiting_page_yes_form(ana_waiting, token),
                                         cookies=ana)
        assert status == 200
        posted = json.loads(payload.decode())
        assert posted["state"] == "posted" and posted["approved_by"] == "Ana"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_old_waiting_page_cannot_approve_the_own_fresh_card(engine):
    """Ana's own card on her waiting page and on its card page in a second
    tab. The books change; the card page's Yes gives a fresh card. The Yes
    form of the waiting page, which still shows the old card, posts nothing."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-mine")))
        assert out["kind"] == "card_waits" and out["waits_for"] == "you"
        token = out["link"].rsplit("/a/", 1)[1]
        ana = await _sign_in(built.app, engine, "Ana")
        old_form = waiting_page_yes_form(await _page(built.app, "/waiting", ana), token)
        card_tab = await _page(built.app, f"/a/{token}", ana)

        _rename_copper_wire(engine, persons["owner"])

        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(card_tab), cookies=ana)
        assert status == 200 and json.loads(payload.decode())["state"] == "waits"

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                             form=old_form, cookies=ana)
            after = picture(pic)
            _assert_stale_yes_refused(built, token, status, payload, before, after, pic)

        fresh_form = waiting_page_yes_form(await _page(built.app, "/waiting", ana), token)
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         form=fresh_form, cookies=ana)
        assert status == 200 and json.loads(payload.decode())["state"] == "posted"

    asyncio.run(scenario())


def test_old_open_page_cannot_approve_the_fresh_card(engine):
    """The same on an open page."""
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        owner = door.person(engine)
        built = build_open(engine, owner)
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-open")))
        token = out["link"].rsplit("/a/", 1)[1]
        first_tab = await _page(built.app, f"/a/{token}", cookies)
        second_tab = await _page(built.app, f"/a/{token}", cookies)

        _rename_copper_wire(engine, owner)

        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(first_tab),
                                         cookies=cookies)
        assert status == 200 and json.loads(payload.decode())["state"] == "waits"

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                             body=card_page_yes_body(second_tab),
                                             cookies=cookies)
            after = picture(pic)
            _assert_stale_yes_refused(built, token, status, payload, before, after, pic)

        fresh_tab = await _page(built.app, f"/a/{token}", cookies)
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/yes",
                                         body=card_page_yes_body(fresh_tab),
                                         cookies=cookies)
        assert status == 200 and json.loads(payload.decode())["state"] == "posted"

    asyncio.run(scenario())
