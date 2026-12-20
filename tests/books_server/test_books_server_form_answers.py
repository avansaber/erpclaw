"""A form answer from the waiting page returns to the waiting page.

The waiting page sends No, Change and Yes as plain HTML forms. Every answer
of ``_answer`` was JSON, so the person saw raw JSON in place of a page.
After the fix a browser form answer (form content type plus ``text/html``
in ``Accept``) gets ``303 See Other`` to ``/waiting`` (with ``?answer=<code>``
for a refusal), and the waiting page shows one fixed reason line above the
cards. Every other client gets JSON exactly as today.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import json
import re
from urllib.parse import urlencode

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server.cards import utcnow
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, approval_status, build_open, changed,
                                       latest_approval, meta, newest_card, picture,
                                       pictures, tool_payload)
import pytest

APPROVER_RIGHTS = ("view", "draft", "approve", "post")
PREPARER_RIGHTS = ("view", "draft")
NOTE = "make it 3"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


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


def _hidden(page: str, element_id: str) -> str | None:
    found = re.search(rf'<input type="hidden" id="{re.escape(element_id)}" value="([^"]*)">',
                      page)
    return html_mod.unescape(found.group(1)) if found else None


async def _priya_card(engine, built, session) -> str:
    async with Client(built.mcp_server, mode="legacy") as client:
        out = tool_payload(await client.call_tool(
            "create_invoice", dict(INVOICE), meta=meta(session)))
    assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
    return newest_card(built, session).page_token


def _rename_copper_wire(engine, owner) -> None:
    rename = door.act(engine, "change_item",
                      {"item": "Copper Wire", "name": "Copper Wire XL"}, owner)
    assert rename["kind"] == "card"
    assert door.approve(engine, rename["card_id"], rename["digest"], owner)["kind"] == "posted"


def _location(headers) -> str:
    found = headers.get("location", [])
    assert found, f"no Location header in {headers}"
    return found[0]


@pytest.mark.postgres_only("roles and grants")
def test_form_yes_goes_back_to_waiting_and_posts(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-yes")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting"
        assert "ledger_entry" in changed(before, after), "the form Yes posted nothing"
        card = built.store.by_token(token, utcnow())
        assert card.state == "posted" and card.answered_by == "Ana"
        fresh_id, _ = latest_approval(pic)
        assert fresh_id == card.card_id
        assert approval_status(pic, fresh_id) != "pending"
        waiting = await _page_text(built.app, "/waiting", ana)
        assert "Waiting for your OK" in waiting
        assert f'/api/cards/{token}/yes' not in waiting

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_no_goes_back_to_waiting_and_declines(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-no")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "no")
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/no",
                form=form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting"
        assert "ledger_entry" not in changed(before, after)
        card = built.store.by_token(token, utcnow())
        assert card.state == "declined" and card.answered_by == "Ana"
        assert approval_status(pic, card.card_id) != "pending"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_change_goes_back_to_waiting_and_asks(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-change")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "change", NOTE)
        status, headers, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/change",
            form=form, cookies=ana, accept=BROWSER_ACCEPT)
        assert status == 303, payload.decode()
        assert _location(headers) == "/waiting"
        card = built.store.by_token(token, utcnow())
        assert card.state == "change_asked" and card.note == NOTE
        assert card.answered_by == "Ana"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_yes_on_stale_card_redirects_and_shows_the_reason(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-stale")
        ana = await _sign_in(built.app, engine, "Ana")
        mo = await _sign_in(built.app, engine, "Mo")
        old_waiting = await _page_text(built.app, "/waiting", ana)
        old_form = _waiting_form(old_waiting, token, "yes")
        assert old_form["version"] == "1"
        mo_page = await _page_text(built.app, f"/a/{token}", mo)
        _rename_copper_wire(engine, persons["owner"])
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            body={"csrf": _hidden(mo_page, "csrf"),
                  "version": int(_hidden(mo_page, "version") or "1")}, cookies=mo)
        assert status == 200, payload.decode()
        assert json.loads(payload.decode())["version"] == 2
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=old_form, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location.startswith("/waiting?answer="), location
        assert "out_of_date" in location, location
        moved = set(changed(before, after)) - {"principal_session"}
        assert moved == set(), f"the stale Yes changed the books: {sorted(moved)}"
        card = built.store.by_token(token, utcnow())
        assert card.state == "waits" and card.version == 2
        shown = await _page_text(built.app, location, ana)
        assert "Nothing was saved." in shown
        assert "out of date" in shown.lower()
        assert "Copper Wire XL" in shown
        assert '<p class="notice">' in shown

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_yes_without_a_version_redirects_out_of_date(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-noversion")))
        assert out["kind"] == "card_waits"
        token = out["link"].rsplit("/a/", 1)[1]
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        form = _waiting_form(waiting, token, "yes")
        bare = {key: value for key, value in form.items() if key != "version"}
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                form=bare, cookies=ana, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert "out_of_date" in location, location
        moved = set(changed(before, after)) - {"principal_session"}
        assert moved == set()
        shown = await _page_text(built.app, location, ana)
        assert "Nothing was saved." in shown
        assert "out of date" in shown.lower()

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_answer_with_a_wrong_csrf_redirects_forged(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-forged")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        good = _waiting_form(waiting, token, "yes")
        for label, bad in (("wrong", {**good, "csrf": "wrong"}),
                           ("missing", {k: v for k, v in good.items() if k != "csrf"})):
            with pictures() as pic:
                before = picture(pic)
                status, headers, _, payload = await _call(
                    built.app, "POST", f"/api/cards/{token}/yes",
                    form=bad, cookies=ana, accept=BROWSER_ACCEPT)
                after = picture(pic)
            assert status == 303, (label, payload.decode())
            location = _location(headers)
            assert location.startswith("/waiting?answer="), (label, location)
            assert "forged" in location, (label, location)
            moved = set(changed(before, after)) - {"principal_session"}
            assert moved == set(), (label, sorted(moved))
            shown = await _page_text(built.app, location, ana)
            assert "Nothing was saved." in shown, label
            assert "did not go through" in shown, label
        card = built.store.by_token(token, utcnow())
        assert card.state == "waits" and card.answered_by is None

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_answer_without_sign_in_redirects(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-nosignin")
        form = {"csrf": "whatever", "version": "1"}
        with pictures() as pic:
            before = picture(pic)
            status, headers, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/no",
                form=form, accept=BROWSER_ACCEPT)
            after = picture(pic)
        assert status == 303, payload.decode()
        location = _location(headers)
        assert location == "/sign-in" or location.startswith("/waiting?answer="), location
        if location.startswith("/waiting"):
            assert "sign_in" in location, location
        assert changed(before, after) == {}
        card = built.store.by_token(token, utcnow())
        assert card.state == "waits"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_json_and_plain_form_answers_stay_json(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        ana = await _sign_in(built.app, engine, "Ana")
        first = await _priya_card(engine, built, "s-json")
        waiting = await _page_text(built.app, "/waiting", ana)
        first_form = _waiting_form(waiting, first, "yes")
        status, headers, _, payload = await _call(
            built.app, "POST", f"/api/cards/{first}/yes",
            body={"csrf": first_form["csrf"], "version": int(first_form["version"])},
            cookies=ana, accept=BROWSER_ACCEPT)
        assert status == 200, payload.decode()
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted" and answered["approved_by"] == "Ana"
        assert headers.get("content-type", [""])[0].startswith("application/json")
        second = await _priya_card(engine, built, "s-plainform")
        waiting = await _page_text(built.app, "/waiting", ana)
        second_form = _waiting_form(waiting, second, "yes")
        status, headers, _, payload = await _call(
            built.app, "POST", f"/api/cards/{second}/yes",
            form=second_form, cookies=ana)
        assert status == 200, payload.decode()
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted" and answered["approved_by"] == "Ana"
        assert headers.get("content-type", [""])[0].startswith("application/json")

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_form_change_with_a_bad_note_redirects(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        token = await _priya_card(engine, built, "s-badnote")
        ana = await _sign_in(built.app, engine, "Ana")
        waiting = await _page_text(built.app, "/waiting", ana)
        base = _waiting_form(waiting, token, "change")
        for label, note in (("empty", ""), ("long", "x" * 501)):
            form = dict(base)
            form["note"] = note
            with pictures() as pic:
                before = picture(pic)
                status, headers, _, payload = await _call(
                    built.app, "POST", f"/api/cards/{token}/change",
                    form=form, cookies=ana, accept=BROWSER_ACCEPT)
                after = picture(pic)
            assert status == 303, (label, payload.decode())
            location = _location(headers)
            assert "note" in location, (label, location)
            moved = set(changed(before, after)) - {"principal_session"}
            assert moved == set(), (label, sorted(moved))
            shown = await _page_text(built.app, location, ana)
            assert "Nothing was saved." in shown, label
            assert "1 to 500" in shown, label
        card = built.store.by_token(token, utcnow())
        assert card.state == "waits"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_unknown_answer_code_shows_no_line_and_echoes_nothing(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Priya"], open_page=False)
        await _priya_card(engine, built, "s-unknown")
        ana = await _sign_in(built.app, engine, "Ana")
        plain = await _page_text(built.app, "/waiting", ana)
        assert '<p class="notice">' not in plain
        for code in ("bogus", "<script>alert(1)</script>", "out_of_date<script>"):
            path = f"/waiting?answer={urlencode({'x': code})[2:]}"
            shown = await _page_text(built.app, path, ana)
            assert '<p class="notice">' not in shown, code
            assert code not in shown, code
            assert "<script>alert(1)" not in shown
        for code, needle in (("out_of_date", "out of date"),
                             ("sign_in_needed", "Sign in"),
                             ("forged_request", "did not go through"),
                             ("note_length", "1 to 500"),
                             ("server_failed", "server failed")):
            shown = await _page_text(built.app, f"/waiting?answer={code}", ana)
            assert '<p class="notice">' in shown, code
            assert needle.lower() in shown.lower(), code
            assert "Nothing was saved." in shown, code

    asyncio.run(scenario())
