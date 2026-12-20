"""Several waiting cards approved with one Yes on the waiting page.

Priya (view and draft) prepares invoices that wait for the owner. The owner
signs in, opens the waiting page, selects cards and answers Yes once. The
route takes each selected card in turn, as its own Yes: the card's token,
its expiry, whether it still waits and the version the page showed are each
checked for that card alone, under that card's own answer lock, before the
door approves it by itself. A JSON client gets one result per card, in the
order sent; a browser goes back to the waiting page, which shows one summary
line and one line for each card.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import json
import re
from urllib.parse import urlencode

from sqlalchemy import func, select

from erpclaw_books_server import page as page_mod
from erpclaw_books_server.cards import utcnow
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import build_open, pictures
import pytest

BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
BOX = re.compile(r'<input type="checkbox" form="approve-selected" name="card" value="([^"]*)">')


def _books(engine) -> dict:
    """The owner, and Priya who may prepare but not approve."""
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Priya", ["view", "draft"], [cid])
    return {"owner": door.person(engine), "Priya": door.person(engine, "Priya")}


def _prepare(engine, priya, customer: str, conversation: str) -> str:
    """Priya's invoice card for one customer; its card id."""
    card = door.act(engine, "create_invoice",
                    {"customer": customer, "items": [{"item": "Circuit Board", "quantity": "2"}]},
                    priya, conversation)
    assert card["kind"] == "card" and card["approvable"] is False, card
    return card["card_id"]


def _change_customer(engine, owner, customer: str) -> None:
    """The owner changes a customer through a card: a row of every card for that customer changes."""
    card = door.act(engine, "change_customer", {"customer": customer, "payment_days": 45}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


async def _call(app, method, path, *, body=None, form=None, cookies=None, accept=None):
    """One HTTP request; ``form`` is a list of (name, value) pairs, so a name may repeat."""
    path_only, _, query = path.partition("?")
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
             "path": path_only, "raw_path": path.encode(), "query_string": query.encode(),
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
    out = {}
    for key, value in start.get("headers", []):
        out.setdefault(key.decode().lower(), []).append(value.decode())
    return start["status"], out, payload.decode()


async def _sign_in(app, engine, name: str) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, headers, payload = await _call(app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload
    return dict(line.split(";", 1)[0].strip().split("=", 1) for line in headers["set-cookie"])


async def _page(app, path: str, cookies: dict) -> str:
    status, _, payload = await _call(app, "GET", path, cookies=cookies)
    assert status == 200, payload
    return payload


def _boxes(page: str) -> dict:
    """Each selectable card on the page: its token to the ``token:version`` its box sends."""
    return {value.rpartition(":")[0]: html_mod.unescape(value) for value in BOX.findall(page)}


def _token_of(built, card_id: str) -> str:
    return next(card.page_token for card in built.store._cards.values() if card.card_id == card_id)


def _depth_at(page: str, index: int) -> int:
    """How many forms are open at a place in the page."""
    return page.count("<form", 0, index) - page.count("</form>", 0, index)


def _batch_form(page: str) -> str:
    found = re.search(r'<form id="approve-selected" class="answers" method="post" action="/api/waiting/yes">'
                      r'(.*?)</form>', page, re.DOTALL)
    assert found, "the waiting page shows no batch form"
    return found.group(1)


@pytest.mark.postgres_only("roles and grants")
def test_the_page_repeats_each_guard_per_card(engine):
    """Test 5: two stored waiting cards; the first changed since the page was shown, so the batch Yes names a
    stale version for it: the first is reported out of date, the second posts. Then a card that no longer
    waits with a live one: the first is reported as no longer waiting, the second posts."""
    async def scenario():
        people = _books(engine)
        built = build_open(engine, people["Priya"], open_page=False)
        first = _prepare(engine, people["Priya"], "Acme Corporation", "conv-first")
        second = _prepare(engine, people["Priya"], "Wayne Enterprises", "conv-second")
        owner = await _sign_in(built.app, engine, "owner")
        shown = await _page(built.app, "/waiting", owner)

        # Each card has its box, outside every form; the one batch form holds no other form.
        boxes = _boxes(shown)
        first_token, second_token = _token_of(built, first), _token_of(built, second)
        assert boxes == {first_token: f"{first_token}:1", second_token: f"{second_token}:1"}
        for match in BOX.finditer(shown):
            assert _depth_at(shown, match.start()) == 0
        inside = _batch_form(shown)
        assert "<form" not in inside
        assert f'<input type="hidden" name="csrf" value="{owner["erpclaw_csrf"]}">' in inside
        assert "Yes, approve selected" in inside and "Yes, go ahead" not in inside
        assert shown.count("Yes, go ahead") == 2

        # In another tab the owner changes Acme and answers the first card alone: a fresh card replaces it.
        _change_customer(engine, door.person(engine), "Acme Corporation")
        status, _, payload = await _call(built.app, "POST", f"/api/cards/{first_token}/yes",
                                         body={"csrf": owner["erpclaw_csrf"], "version": 1}, cookies=owner)
        assert status == 200, payload
        assert (json.loads(payload)["state"], json.loads(payload)["version"]) == ("waits", 2)
        before = _postings(engine)

        # The first page still shows version 1 of the first card.
        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes", cookies=owner, body={
            "csrf": owner["erpclaw_csrf"],
            "cards": [{"token": first_token, "version": 1}, {"token": second_token, "version": 1}]})
        assert status == 200, payload
        stale, posted = json.loads(payload)["results"]
        assert (stale["token"], stale["outcome"], stale["text"]) == (first_token, "out_of_date", page_mod.OUT_OF_DATE)
        assert (stale["card"]["state"], stale["card"]["version"]) == ("waits", 2)
        assert "card_id" not in stale["card"] and "digest" not in stale["card"]
        assert (posted["token"], posted["outcome"]) == (second_token, "posted")
        assert posted["card"]["state"] == "posted" and posted["card"]["approved_by"] == "owner"
        assert posted["text"] == posted["card"]["text"]
        assert _postings(engine) == before + 1
        assert built.store.by_token(first_token, utcnow()).state == "waits"

        # The second card again, now posted, with a live card that Priya prepared since.
        third = _prepare(engine, people["Priya"], "Hooli", "conv-third")
        boxes = _boxes(await _page(built.app, "/waiting", owner))
        third_token = _token_of(built, third)
        assert boxes == {first_token: f"{first_token}:2", third_token: f"{third_token}:1"}
        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes", cookies=owner, body={
            "csrf": owner["erpclaw_csrf"],
            "cards": [{"token": second_token, "version": 1}, {"token": third_token, "version": 1}]})
        assert status == 200, payload
        again, live = json.loads(payload)["results"]
        assert (again["token"], again["outcome"]) == (second_token, "not_waiting")
        assert again["text"] == "This card no longer waits. Nothing was saved."
        assert (live["token"], live["outcome"]) == (third_token, "posted")
        assert _postings(engine) == before + 2

        # Every request-wide guard still holds before any card: the sign-in and the forged-request token.
        chosen = {"cards": [{"token": first_token, "version": 2}]}
        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes",
                                         body={**chosen, "csrf": owner["erpclaw_csrf"]})
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes",
                                         body={**chosen, "csrf": "wrong"}, cookies=owner)
        assert (status, json.loads(payload)) == (403, {"error": "forged_request"})
        # A batch that names no card is the door's refusal, and nothing posts.
        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes",
                                         body={"csrf": owner["erpclaw_csrf"], "cards": []}, cookies=owner)
        assert status == 400 and json.loads(payload)["error"] == "invalid_field", payload
        assert _postings(engine) == before + 2
        assert built.store.by_token(first_token, utcnow()).state == "waits"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_partial_results_show_per_card(engine):
    """Test 6: a browser batch Yes of three cards (one posts, one changed since it was shown, one no longer
    on the server) lands on the waiting page with the summary line, one line for each card in order, the
    posted card under Done and the fresh card ready to select. Then JSON gets one result per card in order.
    In the open mode the owner's batch Yes posts and its record says "open mode"."""
    async def scenario():
        people = _books(engine)
        built = build_open(engine, people["Priya"], open_page=False)
        first = _prepare(engine, people["Priya"], "Acme Corporation", "conv-first")
        second = _prepare(engine, people["Priya"], "Wayne Enterprises", "conv-second")
        third = _prepare(engine, people["Priya"], "Hooli", "conv-third")
        owner = await _sign_in(built.app, engine, "owner")
        shown = await _page(built.app, "/waiting", owner)
        boxes = _boxes(shown)
        first_token, second_token, third_token = (_token_of(built, card) for card in (first, second, third))
        assert set(boxes) == {first_token, second_token, third_token}
        _change_customer(engine, door.person(engine), "Wayne Enterprises")
        before = _postings(engine)

        status, headers, payload = await _call(
            built.app, "POST", "/api/waiting/yes", accept=BROWSER_ACCEPT, cookies=owner,
            form=[("csrf", owner["erpclaw_csrf"]), ("card", boxes[first_token]), ("card", boxes[second_token]),
                  ("card", "gone-token:1")])

        assert status == 303, payload
        [location] = headers["location"]
        assert location.startswith("/waiting?batch=") and "answer=" not in location
        assert _postings(engine) == before + 1
        landed = await _page(built.app, location, owner)
        assert '<p class="notice">1 posted, 1 changed since shown, 1 not found.</p>' in landed
        posted_card = built.store.by_token(first_token, utcnow())
        fresh_card = built.store.by_token(second_token, utcnow())
        assert (posted_card.state, posted_card.answered_by) == ("posted", "owner")
        assert (fresh_card.state, fresh_card.version) == ("waits", 2)
        lines = re.search(r'<ul class="results">(.*?)</ul>', landed, re.DOTALL).group(1)
        items = re.findall(r"<li>(.*?)</li>", lines, re.DOTALL)
        title = html_mod.escape(posted_card.card["title"])
        assert items == [
            f"{title}: {html_mod.escape(posted_card.posted['text'])}",
            f"{html_mod.escape(fresh_card.card['title'])}: It changed since you saw it. Nothing was saved. "
            f'A fresh card waits for your OK. <a href="/a/{second_token}">Open this card</a>',
            "This card is no longer here. Nothing was changed."]
        assert f"{title} — Done (" in landed.split("Done today", 1)[1]
        boxes = _boxes(landed)
        assert boxes == {second_token: f"{second_token}:2", third_token: f"{third_token}:1"}
        # The lines come from what the server kept for this batch, never from the request.
        assert '<ul class="results">' not in await _page(built.app, "/waiting?batch=other", owner)

        status, _, payload = await _call(built.app, "POST", "/api/waiting/yes", cookies=owner, body={
            "csrf": owner["erpclaw_csrf"],
            "cards": [{"token": third_token, "version": 1}, {"token": second_token, "version": 2}]})
        assert status == 200, payload
        answered = json.loads(payload)
        assert [(result["token"], result["outcome"]) for result in answered["results"]] == [
            (third_token, "posted"), (second_token, "posted")]
        assert answered["summary"] == "2 posted."
        assert _postings(engine) == before + 3

        # The open page: the owner's batch Yes of Priya's next card posts, recorded as open mode.
        opened = build_open(engine, door.person(engine))
        cookies = {OPEN_TOKEN_COOKIE: opened.settings.open_token}
        fourth = _prepare(engine, people["Priya"], "Pied Piper", "conv-fourth")
        [value] = _boxes(await _page(opened.app, "/waiting", cookies)).values()
        status, _, payload = await _call(opened.app, "POST", "/api/waiting/yes", cookies=cookies, body={
            "cards": [{"token": value.rpartition(":")[0], "version": 1}]})
        assert status == 200, payload
        [result] = json.loads(payload)["results"]
        assert result["outcome"] == "posted" and result["card"]["approved_by"] == "owner"
        with pictures() as pic, pic.connect() as conn:
            detail = conn.execute(select(m.audit_log.c.detail).where(
                m.audit_log.c.approval_id == fourth, m.audit_log.c.action == "commit:create_invoice")).scalar_one()
        assert json.loads(detail)["open_mode"] == "open mode"

    asyncio.run(scenario())
