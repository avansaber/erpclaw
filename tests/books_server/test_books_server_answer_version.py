"""No and Change carry the card version, as Yes does.

Two pages show one card. The books change, and a Yes on one page gives a
fresh card under the same page token. The other page still shows the old
card. Its No or its Change must not decline the fresh card: the server calls
the door not at all, changes nothing and answers with the fresh card, and
the person answers again. The same holds for the No and Change forms of the
waiting page, and on the open page.

Each answer is sent exactly as the page sends it: the fields that the page
puts into its request are read from the HTML that the server served.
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
NOTE = "make it 3"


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


def card_page_body(page: str, answer: str, note: str | None = None) -> dict:
    """The JSON body that the No or Change button of a card page sends, read
    from the page: the forged-request token, the note of a Change, and the
    version of the card the page shows."""
    assert 'id="no"' in page and 'id="change-send"' in page, "the page shows no answers"
    # The script sends the version with every answer, not only with Yes.
    assert f'send("/{answer}", withVersion(' in page
    body: dict = {"csrf": _hidden_value(page, "csrf") or ""}
    if note is not None:
        body["note"] = note
    version = _hidden_value(page, "version")
    assert version is not None, "the page holds no card version"
    body["version"] = int(version)
    return body


def waiting_page_form(page: str, token: str, answer: str,
                      note: str | None = None) -> dict:
    """The fields that the No or Change form of one card on the waiting page sends."""
    action = re.escape(f'action="/api/cards/{token}/{answer}"')
    found = re.search(rf'<form method="post" {action}>(.*?)</form>', page, re.DOTALL)
    assert found, f"the waiting page shows no {answer} form for this card"
    fields = {html_mod.unescape(name): html_mod.unescape(value) for name, value in
              re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">',
                         found.group(1))}
    assert "version" in fields, f"the {answer} form sends no card version"
    if note is not None:
        fields["note"] = note
    return fields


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


async def _fresh_card(app, token, body, cookies=None) -> dict:
    """A current page answers Yes after the books changed: the fresh card."""
    status, _, payload = await _call(app, "POST", f"/api/cards/{token}/yes",
                                     body=body, cookies=cookies)
    assert status == 200, payload.decode()
    fresh = json.loads(payload.decode())
    assert fresh["state"] == "waits" and fresh["replaces"] is True
    assert fresh["version"] == 2
    return fresh


def _assert_stale_answer_changed_nothing(built, token, status, payload, before, after,
                                         pic, fresh):
    """The stale No or Change reached nothing and answered with the fresh card."""
    assert status == 200, payload.decode()
    answered = json.loads(payload.decode())
    # Only the sign-in session of a signed-in person moves (its last-seen time).
    moved = set(changed(before, after)) - {"principal_session"}
    assert moved == set(), f"the old page answered the fresh card: {sorted(moved)}"
    assert answered["state"] == "waits"
    assert answered["version"] == fresh["version"]
    assert "note" not in answered and answered.get("approved_by") is None
    assert "Copper Wire XL" in json.dumps(answered["rows"])
    card = built.store.by_token(token, utcnow())
    assert card.state == WAITS and card.outcome is None and card.note is None
    assert not card.event.is_set()
    fresh_id, _ = latest_approval(pic)
    assert fresh_id == card.card_id
    assert approval_status(pic, fresh_id) == "pending"
    blob = json.dumps(answered)
    assert "card_id" not in blob and "digest" not in blob
    assert card.card_id not in blob and card.digest not in blob


@pytest.mark.postgres_only("roles and grants")
def test_old_card_page_no_and_change_get_the_fresh_card(engine):
    """Ana and Mo open Priya's card. The books change; Ana's Yes gives a
    fresh card. Mo's page still shows the old card: its No and its Change
    decline nothing and show the fresh card. After a reload, Mo's No works."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-page")
        ana = await _sign_in(built.app, engine, "Ana")
        mo = await _sign_in(built.app, engine, "Mo")
        ana_page = await _page(built.app, f"/a/{token}", ana)
        mo_page = await _page(built.app, f"/a/{token}", mo)
        assert _hidden_value(mo_page, "version") == "1"

        _rename_copper_wire(engine, persons["owner"])
        fresh = await _fresh_card(built.app, token, {
            "csrf": _hidden_value(ana_page, "csrf"),
            "version": int(_hidden_value(ana_page, "version"))}, ana)

        for answer, note in (("no", None), ("change", NOTE)):
            with pictures() as pic:
                before = picture(pic)
                status, _, payload = await _call(
                    built.app, "POST", f"/api/cards/{token}/{answer}",
                    body=card_page_body(mo_page, answer, note), cookies=mo)
                after = picture(pic)
                _assert_stale_answer_changed_nothing(built, token, status, payload,
                                                     before, after, pic, fresh)

        mo_page = await _page(built.app, f"/a/{token}", mo)
        assert "Copper Wire XL" in mo_page and _hidden_value(mo_page, "version") == "2"
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/no",
                                         body=card_page_body(mo_page, "no"), cookies=mo)
        assert status == 200
        assert json.loads(payload.decode())["state"] == "declined"
        with pictures() as pic:
            fresh_id, _ = latest_approval(pic)
            assert approval_status(pic, fresh_id) != "pending"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_old_card_page_change_then_fresh_change_asks_the_change(engine):
    """A stale Change gets the fresh card; the Change from the reloaded page
    reaches the door with its note."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-change")
        ana = await _sign_in(built.app, engine, "Ana")
        old_page = await _page(built.app, f"/a/{token}", ana)
        tab = await _page(built.app, f"/a/{token}", ana)

        _rename_copper_wire(engine, persons["owner"])
        fresh = await _fresh_card(built.app, token, {
            "csrf": _hidden_value(tab, "csrf"),
            "version": int(_hidden_value(tab, "version"))}, ana)

        with pictures() as pic:
            before = picture(pic)
            status, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/change",
                body=card_page_body(old_page, "change", NOTE), cookies=ana)
            after = picture(pic)
            _assert_stale_answer_changed_nothing(built, token, status, payload,
                                                 before, after, pic, fresh)

        new_page = await _page(built.app, f"/a/{token}", ana)
        status, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/change",
            body=card_page_body(new_page, "change", NOTE), cookies=ana)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "change_asked" and answered["note"] == NOTE

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_old_waiting_page_no_and_change_get_the_fresh_card(engine):
    """Ana's waiting page lists Priya's card. Mo's Yes after the books changed
    gives a fresh card. The No and Change forms of Ana's old waiting page
    decline nothing and get the fresh card; after a reload, her No works."""
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-waiting")
        ana = await _sign_in(built.app, engine, "Ana")
        mo = await _sign_in(built.app, engine, "Mo")
        old_waiting = await _page(built.app, "/waiting", ana)
        mo_page = await _page(built.app, f"/a/{token}", mo)

        _rename_copper_wire(engine, persons["owner"])
        fresh = await _fresh_card(built.app, token, {
            "csrf": _hidden_value(mo_page, "csrf"),
            "version": int(_hidden_value(mo_page, "version"))}, mo)

        for answer, note in (("no", None), ("change", NOTE)):
            form = waiting_page_form(old_waiting, token, answer, note)
            assert form["version"] == "1"
            with pictures() as pic:
                before = picture(pic)
                status, _, payload = await _call(
                    built.app, "POST", f"/api/cards/{token}/{answer}",
                    form=form, cookies=ana)
                after = picture(pic)
                _assert_stale_answer_changed_nothing(built, token, status, payload,
                                                     before, after, pic, fresh)

        new_waiting = await _page(built.app, "/waiting", ana)
        assert "Copper Wire XL" in new_waiting
        form = waiting_page_form(new_waiting, token, "no")
        assert form["version"] == "2"
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{token}/no",
                                         form=form, cookies=ana)
        assert status == 200
        assert json.loads(payload.decode())["state"] == "declined"

    asyncio.run(scenario())


def test_old_open_page_no_and_change_get_the_fresh_card(engine):
    """The same on an open page, with a Change that
    reaches the door once the page shows the fresh card."""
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
        fresh = await _fresh_card(built.app, token, {
            "csrf": "", "version": int(_hidden_value(first_tab, "version"))}, cookies)

        for answer, note in (("no", None), ("change", NOTE)):
            with pictures() as pic:
                before = picture(pic)
                status, _, payload = await _call(
                    built.app, "POST", f"/api/cards/{token}/{answer}",
                    body=card_page_body(second_tab, answer, note), cookies=cookies)
                after = picture(pic)
                _assert_stale_answer_changed_nothing(built, token, status, payload,
                                                     before, after, pic, fresh)

        fresh_tab = await _page(built.app, f"/a/{token}", cookies)
        status, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/change",
            body=card_page_body(fresh_tab, "change", NOTE), cookies=cookies)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "change_asked" and answered["note"] == NOTE

    asyncio.run(scenario())


def test_a_version_that_is_no_number_answers_nothing(engine):
    """A No or a Change whose version is not a whole number (text, a
    boolean, a fraction) is not the version of the stored card: nothing is
    declined, and the answer is the stored card."""
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        owner = door.person(engine)
        built = build_open(engine, owner)
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-junk")))
        token = out["link"].rsplit("/a/", 1)[1]
        with pictures() as pic:
            before = picture(pic)
            for answer in ("no", "change"):
                for junk in ("one", True, 1.0, None, [1], "-1", "0"):
                    body = {"version": junk}
                    if answer == "change":
                        body["note"] = NOTE
                    status, _, payload = await _call(
                        built.app, "POST", f"/api/cards/{token}/{answer}", body=body,
                        cookies=cookies)
                    assert status == 200, payload.decode()
                    answered = json.loads(payload.decode())
                    assert answered["state"] == "waits", (answer, junk)
                    assert answered["version"] == 1
            assert changed(before, picture(pic)) == {}
        card = built.store.by_token(token, utcnow())
        assert card.state == WAITS and card.outcome is None

    asyncio.run(scenario())
