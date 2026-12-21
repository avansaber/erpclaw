"""A browser answer that does not save says so on the waiting page.

A browser form answer goes back to ``/waiting`` with a reason code,
but a Yes the door refuses, a fresh card after the recheck, an answer to a
card that no longer waits or is too old, and an answer to a token the store
no longer holds all land on a bare ``/waiting`` with no line. After the fix
each gets its own code and line (the refused line carries the card's own
refusal text, read from the card's state and escaped, never from the
request), the approver sees the cards they answered under Done, and the
closed list holds no code that nothing sends. JSON answers keep their
shapes.
"""
from __future__ import annotations

import asyncio
import ast
import html as html_mod
import json
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server import page as page_mod
from erpclaw_books_server.cards import utcnow
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, Elicitation, approval_status,
                                       build_open, changed, meta, newest_card,
                                       picture, pictures, tool_payload,
                                       wait_for)
import pytest

APPROVER_RIGHTS = ("view", "draft", "approve", "post")
PREPARER_RIGHTS = ("view", "draft")
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

#: The closed list of waiting-page reason codes and their lines.
LINES = {
    "out_of_date": "This page is out of date. Nothing was saved.",
    "sign_in_needed": "Sign in to answer. Nothing was saved.",
    "forged_request": "That answer did not go through. Nothing was saved.",
    "note_length": "The note holds 1 to 500 characters. Nothing was saved.",
    "server_failed": "The server failed. Nothing was saved.",
    "not_prepared": "Not every card could be prepared. Try again later.",
    "refused": "The books did not accept this answer. Nothing was saved.",
    "not_waiting": "This card no longer waits. Nothing was saved.",
    "too_old": "This card is too old. Nothing was saved. Ask again in the chat.",
    "not_found": "This card is no longer here. Nothing was changed.",
    "not_withdrawn": "The consent was not withdrawn. Nothing was changed.",
    "withdraw_forbidden": "Only a person who may approve a hosted model consent may withdraw one. "
                          "Nothing was changed.",
    "withdraw_upgrade": "Update these books before withdrawing a hosted model consent. Nothing was changed.",
}


def _make_persons(engine) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        for name, rights in (("Ana", APPROVER_RIGHTS), ("Mo", APPROVER_RIGHTS),
                             ("Priya", PREPARER_RIGHTS)):
            administration.add_principal(conn, name, ["view"], [cid])
            administration.grant(conn, name, list(rights), cid)
    return {name: door.person(engine, name) for name in ("owner", "Ana", "Mo", "Priya")}


async def _call(app, method, path, *, body=None, form=None, cookies=None, accept=None):
    """One HTTP request; returns status, headers, cookies set and payload."""
    if "?" in path:
        path_only, query = path.split("?", 1)
        query_bytes = query.encode()
    else:
        path_only, query_bytes = path, b""
    if form is not None:
        raw = urlencode(form).encode()
        kind = b"application/x-www-form-urlencoded"
    else:
        raw = b"" if body is None else json.dumps(body).encode()
        kind = b"application/json"
    headers = [(b"content-type", kind), (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    if accept is not None:
        headers.append((b"accept", accept.encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path_only, "raw_path": path.encode(), "query_string": query_bytes,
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
    headers_out = {}
    for key, value in start.get("headers", []):
        headers_out.setdefault(key.decode().lower(), []).append(value.decode())
    set_cookies = headers_out.get("set-cookie", [])
    return start["status"], headers_out, set_cookies, payload


async def _sign_in(app, engine, name) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, _, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for line in set_cookies:
        first = line.split(";", 1)[0].strip()
        key, value = first.split("=", 1)
        cookies[key] = value.strip('"')
    return cookies


async def _page_text(app, path, cookies=None) -> str:
    status, _, _, payload = await _call(app, "GET", path, cookies=cookies)
    assert status == 200, payload.decode()
    return payload.decode()


def _waiting_form(page: str, token: str, answer: str, note: str | None = None) -> dict:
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


async def _priya_card(engine, built, session) -> str:
    async with Client(built.mcp_server, mode="legacy") as client:
        out = tool_payload(await client.call_tool(
            "create_invoice", dict(INVOICE), meta=meta(session)))
    assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
    return newest_card(built, session).page_token


def _location(headers) -> str:
    found = headers.get("location", [])
    assert found, f"no Location header in {headers}"
    return found[0]


def _revoke(engine, name: str, rights: list) -> None:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.revoke(conn, name, rights, cid)


@pytest.mark.postgres_only("roles and grants")
def test_browser_yes_refused_shows_books_text_and_saves_nothing(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-refused")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        _revoke(engine, "Ana", ["approve"])
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
            assert status == 303, payload.decode()
            location = _location(headers)
            assert location == "/waiting?answer=refused", location
            assert "ledger_entry" not in changed(before, after)
            card = built.store.by_token(token, utcnow())
            assert card.state == "refused" and card.answered_by == "Ana"
            assert card.refusal_text
            assert approval_status(pic, card.card_id) == "pending"
        shown = await _page_text(built.app, location, ana)
        assert '<p class="notice">' in shown
        assert LINES["refused"] in shown
        assert card.refusal_text in shown
        # A JSON client still gets the stored state with its shape.
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            body={"csrf": form["csrf"], "version": int(form["version"])},
            cookies=ana)
        assert status == 200, payload.decode()
        answered = json.loads(payload.decode())
        assert answered["state"] == "refused"
        assert answered["text"] == card.refusal_text

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_refused_line_escapes_the_books_text(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-escape")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        _revoke(engine, "Ana", ["approve"])
        status, headers, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            form=form, cookies=ana, accept=BROWSER_ACCEPT)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting?answer=refused"
        card = built.store.by_token(token, utcnow())
        assert card.state == "refused"
        card.refusal_text = '<script>alert("x")</script> & <b>bold</b>'
        shown = await _page_text(built.app, "/waiting?answer=refused", ana)
        assert LINES["refused"] in shown
        assert "&lt;script&gt;" in shown
        assert "<script>alert" not in shown
        assert "<b>bold</b>" not in shown
        # A text smuggled in the query is never read: the page shows the
        # card's own text only.
        shown = await _page_text(
            built.app, "/waiting?answer=refused&text=%3Cscript%3Eevil%3C%2Fscript%3E", ana)
        assert "<script>evil</script>" not in shown
        assert "&lt;script&gt;" in shown

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_browser_yes_after_recheck_redirects_out_of_date(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-fresh")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        assert form["version"] == "1"
        rename = door.act(engine, "change_item",
                          {"item": "Copper Wire", "name": "Copper Wire XL"},
                          persons["owner"])
        assert rename["kind"] == "card"
        assert door.approve(engine, rename["card_id"], rename["digest"],
                            persons["owner"])["kind"] == "posted"
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/waiting?answer=out_of_date", location
        assert "ledger_entry" not in changed(before, after)
        card = built.store.by_token(token, utcnow())
        assert card.state == "waits" and card.version == 2
        shown = await _page_text(built.app, location, ana)
        assert LINES["out_of_date"] in shown
        assert "Copper Wire XL" in shown

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_browser_answer_to_decided_card_redirects_not_waiting(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-decided")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/no",
            body={"csrf": form["csrf"], "version": int(form["version"])},
            cookies=ana)
        assert status == 200, payload.decode()
        assert json.loads(payload.decode())["state"] == "declined"
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/waiting?answer=not_waiting", location
        moved = set(changed(before, after)) - {"principal_session"}
        assert moved == set(), f"the second answer changed the books: {sorted(moved)}"
        card = built.store.by_token(token, utcnow())
        assert card.state == "declined"
        shown = await _page_text(built.app, location, ana)
        assert LINES["not_waiting"] in shown

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_browser_answer_to_expired_card_redirects_too_old(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-old")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        card = built.store.by_token(token, utcnow())
        card.expires_at = utcnow() - timedelta(seconds=1)
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/waiting?answer=too_old", location
        assert "ledger_entry" not in changed(before, after)
        assert card.state == "too_old"
        shown = await _page_text(built.app, location, ana)
        assert LINES["too_old"] in shown

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_browser_answer_to_unknown_token_redirects_not_found(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        ana = await _sign_in(built.app, engine, "Ana")
        form = {"csrf": ana["erpclaw_csrf"], "version": "1"}
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", "/api/cards/no-such-token/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/waiting?answer=not_found", location
        moved = set(changed(before, after)) - {"principal_session"}
        assert moved == set(), f"the unknown token changed the books: {sorted(moved)}"
        shown = await _page_text(built.app, location, ana)
        assert LINES["not_found"] in shown
        # A JSON client gets today's answer: the plain 404.
        status, headers, _, payload = await _call(
            built.app, "POST", "/api/cards/no-such-token/yes",
            body={"csrf": ana["erpclaw_csrf"], "version": 1}, cookies=ana)
        assert status == 404, payload.decode()
        assert payload == b"Not found"
        assert headers.get("content-type", [""])[0].startswith("text/plain")

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_approver_sees_answered_card_under_done(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-done")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        status, headers, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            form=form, cookies=ana, accept=BROWSER_ACCEPT)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting"
        card = built.store.by_token(token, utcnow())
        assert card.state == "posted" and card.answered_by == "Ana"
        title = html_mod.escape(str(card.card.get("title") or card.action))
        shown = await _page_text(built.app, "/waiting", ana)
        assert "Nothing waits for you." in shown
        done = shown.split("Done today", 1)[1]
        assert title in done
        assert f"{title} \u2014 Done (" in done
        # The preparer still sees her own card under Done too.
        priya = await _sign_in(built.app, engine, "Priya")
        shown = await _page_text(built.app, "/waiting", priya)
        assert f"{title} \u2014 Done (" in shown.split("Done today", 1)[1]
        # And the JSON payload carries the answered card with its state.
        status, _, _, payload = await _call(
            built.app, "GET", "/api/waiting", cookies=ana)
        assert status == 200, payload.decode()
        got = json.loads(payload.decode())
        assert [entry["state"] for entry in got["done"]] == ["posted"]

    asyncio.run(scenario())


def test_open_mode_browser_yes_redirects_and_lists_done(engine):
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        owner = door.person(engine)
        built = build_open(engine, owner)
        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-open")))
            await wait_for(lambda: elicit.requests)
            token = newest_card(built, "s-open").page_token
            waiting = await _page_text(built.app, "/waiting", cookies)
            form = _waiting_form(waiting, token, "yes")
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=cookies, accept=BROWSER_ACCEPT)
            assert status == 303, payload.decode()
            assert _location(headers) == "/waiting"
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted"
            card = built.store.by_token(token, utcnow())
            assert card.state == "posted"
            title = html_mod.escape(str(card.card.get("title") or card.action))
            shown = await _page_text(built.app, "/waiting", cookies)
            assert f"{title} \u2014 Done (" in shown.split("Done today", 1)[1]

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_server_failure_redirects_show_the_line(engine):
    async def scenario():
        # The open-mode redirect: the approver lookup fails.
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        owner = door.person(engine)
        built = build_open(engine, owner)
        open_cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-failopen")))
            await wait_for(lambda: elicit.requests)
            token = newest_card(built, "s-failopen").page_token
            waiting = await _page_text(built.app, "/waiting", open_cookies)
            form = _waiting_form(waiting, token, "yes")
            with pictures() as pic:
                before = picture(pic)
                with mock.patch.object(door, "person",
                                       side_effect=RuntimeError("boom")):
                    status, headers, _, payload = await _call(
                        built.app, "POST", f"/api/cards/{token}/yes",
                        form=form, cookies=open_cookies, accept=BROWSER_ACCEPT)
                after = picture(pic)
            assert status == 303, payload.decode()
            location = _location(headers)
            assert location == "/waiting?answer=server_failed", location
            assert changed(before, after) == {}
            card = built.store.by_token(token, utcnow())
            assert card.state == "waits"
            shown = await _page_text(built.app, location, open_cookies)
            assert LINES["server_failed"] in shown
            status, _, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/no", body={},
                cookies=open_cookies)
            assert status == 200, payload.decode()
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "declined"

        # The door redirect: the approval itself fails.
        persons = _make_persons(engine)
        signed = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, signed, "s-faildoor")
        ana = await _sign_in(signed.app, engine, "Ana")
        waiting = await _page_text(signed.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        with pictures() as pic:
            before = picture(pic)
            with mock.patch.object(door, "approve",
                                   side_effect=RuntimeError("boom")):
                status, headers, _, payload = await _call(
                    signed.app, "POST", f"/api/cards/{token}/yes",
                    form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/waiting?answer=server_failed", location
        moved = set(changed(before, after)) - {"principal_session"}
        assert moved == set()
        card = signed.store.by_token(token, utcnow())
        assert card.state == "waits"
        shown = await _page_text(signed.app, location, ana)
        assert LINES["server_failed"] in shown
        # With the failure gone the same answer posts.
        status, headers, _, payload = await _call(
            signed.app, "POST", f"/api/cards/{token}/yes",
            form=form, cookies=ana, accept=BROWSER_ACCEPT)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting"
        assert signed.store.by_token(token, utcnow()).state == "posted"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_every_answer_code_is_sent_and_shown(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        first = await _priya_card(engine, built, "s-w1")
        second = await _priya_card(engine, built, "s-w2")
        third = await _priya_card(engine, built, "s-w3")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        yes = {token: _waiting_form(waiting, token, "yes")
               for token in (first, second, third)}
        change = _waiting_form(waiting, third, "change", "")

        async def shows(code: str, *, form=None, path=None, cookies=ana,
                        fail_door: bool = False) -> None:
            if fail_door:
                asker = mock.patch.object(door, "approve",
                                          side_effect=RuntimeError("boom"))
                asker.start()
            else:
                asker = None
            try:
                status, headers, _, payload = await _call(
                    built.app, "POST", path, form=form, cookies=cookies,
                    accept=BROWSER_ACCEPT)
            finally:
                if asker is not None:
                    asker.stop()
            assert status == 303, (code, payload.decode())
            location = _location(headers)
            assert location == f"/waiting?answer={code}", (code, location)
            shown = await _page_text(built.app, location, ana)
            assert '<p class="notice">' in shown, code
            assert LINES[code] in shown, code

        # A decided card and an expired card for the later codes.
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{first}/no",
            body={"csrf": yes[first]["csrf"], "version": 1}, cookies=ana)
        assert status == 200, payload.decode()
        built.store.by_token(second, utcnow()).expires_at = (
            utcnow() - timedelta(seconds=1))

        await shows("sign_in_needed", form=yes[third],
                    path=f"/api/cards/{third}/yes", cookies=None)
        await shows("forged_request",
                    form={**yes[third], "csrf": "wrong"},
                    path=f"/api/cards/{third}/yes")
        await shows("note_length", form=change,
                    path=f"/api/cards/{third}/change")
        bare = {key: value for key, value in yes[third].items()
                if key != "version"}
        await shows("out_of_date", form=bare,
                    path=f"/api/cards/{third}/yes")
        await shows("not_waiting", form=yes[first],
                    path=f"/api/cards/{first}/yes")
        await shows("too_old", form=yes[second],
                    path=f"/api/cards/{second}/yes")
        await shows("not_found",
                    form={"csrf": ana["erpclaw_csrf"], "version": "1"},
                    path="/api/cards/no-such-token/yes")
        await shows("server_failed", form=yes[third],
                    path=f"/api/cards/{third}/yes", fail_door=True)
        _revoke(engine, "Ana", ["approve"])
        await shows("refused", form=yes[third],
                    path=f"/api/cards/{third}/yes")
        card = built.store.by_token(third, utcnow())
        assert card.state == "refused"
        shown = await _page_text(built.app, "/waiting?answer=refused", ana)
        assert card.refusal_text in shown

        # Nothing from the request is echoed into the page: an unknown code
        # and the removed aliases show no line at all, and markup in the
        # query is never rendered.
        for code in ("bogus", "forged", "note", "server_error"):
            path = f"/waiting?answer={urlencode({'x': code})[2:]}"
            shown = await _page_text(built.app, path, ana)
            assert '<p class="notice">' not in shown, code
        for code in ("<script>alert(1)</script>", "refused<script>"):
            path = f"/waiting?answer={urlencode({'x': code})[2:]}"
            shown = await _page_text(built.app, path, ana)
            assert '<p class="notice">' not in shown, code
            assert code not in shown, code
            assert "<script>alert(1)" not in shown

    asyncio.run(scenario())


def test_closed_answer_list_has_no_dead_code():
    src = Path(page_mod.__file__).read_text()
    listed: set | None = None
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Dict):
            continue
        keys = [entry.value for entry in node.keys
                if isinstance(entry, ast.Constant)]
        if "out_of_date" in keys and "sign_in_needed" in keys:
            listed = set(keys)
    assert listed == set(LINES), (
        f"the waiting page lists {sorted(listed or [])}, "
        f"expected {sorted(LINES)}")
    sent = set(re.findall(r"/waiting\?answer=([A-Za-z_]+)", src))
    assert sent == set(LINES), (
        f"the redirects send {sorted(sent)}, expected {sorted(LINES)}")
