"""A person who may approve a hosted-model consent withdraws it, through the model or on the books page.

Real books (no test or demo mark), one live consent for the Anthropic route. The withdrawal is a card: asked of the
model it goes to the provider under the consent, which is still live at that moment; on the books page it needs no
model at all. Once approved, it counts at the next check: the chat program's check before its next model request
shows a new consent card and sends nothing, and the books gate asks too. A books call already past the gate returns
its answer; nothing is cancelled. A consent card of the same route that still waits ends with the withdrawal, so a
Yes on it cannot make the consent live again; a card of another route still waits.
"""
from __future__ import annotations

import asyncio
import json
import threading
from urllib.parse import urlencode, urlsplit

import anyio
import pytest
from mcp import Client
from mcp.types import CallToolResult
from sqlalchemy import delete, select

from erpclaw_books_server import tools as server_tools
from erpclaw_books_server.app import build_app
from erpclaw_books_server.cards import utcnow
from erpclaw_core import administration, approvals, db, door
from erpclaw_core import models as m
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from erpclaw_core.hosted_consent import consent_matches_route, live_consent, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY
from test_books_server_helpers import Elicitation, Notes, asgi_full, make_settings, newest_card, tool_payload, wait_for

TOOL = "withdraw_hosted_consent"
CHECK = "check_consent"
ADDRESS = "models.example.test:443"
ANTHROPIC = "anthropic/claude-sonnet-5-5"
OPENROUTER = "openrouter/qwen/qwen3.5-9b"
PICK = {"provider": "anthropic", "model": "claude-sonnet-5-5"}
LIVE = {"kind": "consent", "consent": "live"}
TITLE = "Withdraw a hosted model consent"
WITHDRAWN = ("Withdrawn. The assistant asks again at the next consent check for Claude Sonnet 5.5 from Anthropic "
             "on this connection. What was already sent can't be recalled.")
ENDED = ("The consent for this model was withdrawn, so this card can no longer be approved; nothing was saved.")
GIVEN_ELSEWHERE = ("This model was approved on another card, so this card is not needed any more. Nothing was saved "
                   "with it.")


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    assert door.books_marked(engine) is False
    return engine


class Server:
    """One books server whose chat person can change between calls, as two people on one server."""

    def __init__(self, engine, person: dict):
        self.person = person
        self.built = build_app(engine, settings=make_settings(open_page=False),
                               person_resolver=lambda ctx: self.person)
        self.app, self.store = self.built.app, self.built.store


def _meta(session: str, route: str | None) -> dict:
    out = {"ai.opencode/sessionID": session, "erpclaw/endpoint": ADDRESS}
    if route is not None:
        out["erpclaw/route"] = route
    return out


async def _check(client, session: str, route: str = ANTHROPIC) -> dict:
    return tool_payload(await client.call_tool(CHECK, {}, meta=_meta(session, route)))


async def _metric(client, session: str, route: str = ANTHROPIC) -> dict:
    return tool_payload(await client.call_tool("get_metric", {"metric": "receivables"}, meta=_meta(session, route)))


async def _call(app, method, path, *, body=None, form=None, cookies=None, accept=None):
    """One HTTP request; returns the status, the response headers (name, value) and the payload."""
    if form is not None:
        raw, kind = urlencode(form).encode(), b"application/x-www-form-urlencoded"
    else:
        raw, kind = (b"" if body is None else json.dumps(body).encode()), b"application/json"
    headers = [(b"content-type", kind), (b"content-length", str(len(raw)).encode())]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))
    if accept is not None:
        headers.append((b"accept", accept.encode()))
    url = urlsplit(path)
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http", "path": url.path,
             "raw_path": url.path.encode(), "query_string": url.query.encode(), "headers": headers,
             "client": ("testclient", 50000), "server": ("testserver", 80)}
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
    return start["status"], [(k.decode().lower(), v.decode()) for k, v in start.get("headers", [])], payload


def _header(headers, name: str) -> str | None:
    return next((value for key, value in headers if key == name), None)


async def _sign_in(engine, app, name: str) -> dict:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, headers, payload = await _call(app, "POST", "/api/sign-in", body={"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = {}
    for key, value in headers:
        if key == "set-cookie":
            cookie_name, cookie_value = value.split(";", 1)[0].split("=", 1)
            cookies[cookie_name] = cookie_value.strip('"')
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies


async def _shown(app, cookies, token) -> dict:
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", cookies=cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


async def _yes(app, cookies, token) -> dict:
    shown = await _shown(app, cookies, token)
    status, _, payload = await _call(app, "POST", f"/api/cards/{token}/yes", cookies=cookies,
                                     body={"csrf": cookies["erpclaw_csrf"], "version": shown["version"]})
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


async def _withdraw_on_page(app, cookies, pick=PICK) -> tuple[int, dict]:
    status, _, payload = await _call(app, "POST", "/api/consents/withdraw", cookies=cookies,
                                     body={"csrf": cookies["erpclaw_csrf"], **pick})
    return status, json.loads(payload.decode())


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _live(engine, provider="anthropic", model="claude-sonnet-5-5") -> bool:
    route = route_for_request(provider, model, endpoint=ADDRESS)
    with engine.connect() as conn:
        return consent_matches_route(live_consent(conn, _company(engine), route), route)


def _give_consent(engine, provider="anthropic", model="claude-sonnet-5-5") -> None:
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"],
                             dict(route_for_request(provider, model, endpoint=ADDRESS)))
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"


def _approval(engine, card_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one())


def test_a_person_who_may_approve_withdraws_and_the_next_request_asks_again(real_books):
    """The owner gives the consent on the card the chat program's check shows, then asks the model to withdraw it:
    the tool is offered, the call goes under the live consent, and its card is answered on the page. After the Yes
    the chat program's check before the next model request gets a new consent card and the books gate asks too; a
    Yes on the new card makes the route live again."""
    async def scenario():
        server = Server(real_books, door.person(real_books))
        cookies = await _sign_in(real_books, server.app, "owner")
        elicit = Elicitation("accept")
        async with Client(server.built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            waiting = asyncio.ensure_future(_check(client, "s-ask"))
            await wait_for(lambda: elicit.requests)
            first = newest_card(server.built, "s-ask")
            assert first.action == "consent_hosted_model"
            assert (await _yes(server.app, cookies, first.page_token))["state"] == "posted"
            assert await asyncio.wait_for(waiting, 15) == LIVE

            withdrawal = next(tool for tool in (await client.list_tools()).tools if tool.name == TOOL)
            assert "consent_id" in withdrawal.input_schema["properties"]
            other_route = route_fields("hosted", PICK["provider"], PICK["model"], "second.example.org")
            other = approvals.propose(real_books, REGISTRY.contracts["consent_hosted_model"], other_route)
            assert approvals.approve(real_books, other.approval_id, other.digest).status == "committed"
            selection = PICK | {"consent_id": first.card_id}
            asking = asyncio.ensure_future(client.call_tool(TOOL, selection, meta=_meta("s-ask", ANTHROPIC)))
            await wait_for(lambda: len(elicit.requests) == 2)
            card = newest_card(server.built, "s-ask")
            assert card.action == TOOL
            shown = await _shown(server.app, cookies, card.page_token)
            assert shown["title"] == TITLE and shown["approvable"] is True
            rows = {row["label"]: row["value"] for row in shown["rows"]}
            assert (rows["Provider"], rows["Model"], rows["Given by"]) == ("Anthropic", "Claude Sonnet 5.5", "owner")
            assert _live(real_books)  # nothing is withdrawn before the Yes
            answered = await _yes(server.app, cookies, card.page_token)
            assert answered["state"] == "posted" and answered["text"] == WITHDRAWN, answered
            told = tool_payload(await asyncio.wait_for(asking, 15))
            assert told["kind"] == "posted" and told["text"] == f"{WITHDRAWN} {told['approved_by']} approved the card.", told

        with real_books.connect() as conn:
            statuses = dict(conn.execute(select(m.hosted_books_consent.c.approval_id,
                                                m.hosted_books_consent.c.status)).all())
            assert statuses == {first.card_id: "withdrawn", other.approval_id: "live"}
        assert not _live(real_books)
        async with Client(server.built.mcp_server, mode="legacy") as client:
            # the next model request waits: the check shows a new consent card, and the books gate holds back
            again = await _check(client, "s-ask")
            assert again["kind"] == "card_waits" and again["action"] == "consent_hosted_model", again
            assert again["waits_for"] == "you", again
            fresh = newest_card(server.built, "s-ask")
            assert fresh.card_id != first.card_id and fresh.action == "consent_hosted_model"
            held = await _metric(client, "s-ask")
            assert held["kind"] == "card_waits" and held["action"] == "consent_hosted_model", held
            assert "data" not in held
            # a new Yes counts again
            assert (await _yes(server.app, cookies, fresh.page_token))["state"] == "posted"
            assert await _check(client, "s-ask") == LIVE
            reads = await _metric(client, "s-ask")
            assert reads["kind"] == "read" and reads["data"]["value"] == "4870.00", reads

    asyncio.run(scenario())


@pytest.mark.postgres_only("more than one person in one books file")
@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_a_waiting_consent_card_of_the_route_ends_with_the_withdrawal(real_books, monkeypatch, batch):
    """Consent cards of Mgr (who may approve and post, not manage secrets) wait for a person who may approve them,
    one for the Anthropic route and one for the OpenRouter route. The owner gives the Anthropic consent on a card of
    their own: that Yes ends Mgr's earlier Anthropic cards, on this server and on a second one, as it does every
    waiting card of its route. One more check of Mgr on each server read no consent before the Yes and makes its
    Anthropic card after it, so those cards still wait. The owner then withdraws the consent on the page. Both late
    cards end with the withdrawal in the books, the one of this server on the server too, and the owner's Yes on it
    saves nothing; the OpenRouter card still waits. Mgr's next check on each server makes a new card."""
    with real_books.begin() as conn:
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"], [_company(real_books)])

    async def scenario():
        owner, mgr = door.person(real_books), door.person(real_books, "Mgr")
        server = Server(real_books, mgr)
        cookies = await _sign_in(real_books, server.app, "owner")
        remote = Server(real_books, mgr)
        async with Client(server.built.mcp_server, mode="legacy") as client, \
                Client(remote.built.mcp_server, mode="legacy") as remote_client:
            for route in (ANTHROPIC, OPENROUTER):
                theirs = await _check(client, "s-mgr", route)
                assert theirs["waits_for"] == "another person", theirs
            early, other = (card for card in sorted(server.store._cards.values(), key=lambda c: c.seq))
            assert early.card["fields"]["provider"] == "anthropic" and other.card["fields"]["provider"] == "openrouter"

            assert (await _check(remote_client, "s-remote"))["waits_for"] == "another person"
            remote_old = newest_card(remote.built, "s-remote")

            # a check of Mgr on each server that reads no consent before the owner's Yes, and makes its card after
            given, held_back = threading.Event(), []
            propose = server_tools._propose_consent_sync

            def propose_after_the_yes(engine, route, person):
                if person["id"] == mgr["id"]:
                    held_back.append(person["id"])
                    assert given.wait(15)
                return propose(engine, route, person)

            monkeypatch.setattr(server_tools, "_propose_consent_sync", propose_after_the_yes)
            late_check = asyncio.create_task(_check(client, "s-late"))
            remote_late_check = asyncio.create_task(_check(remote_client, "s-remote-late"))
            await wait_for(lambda: len(held_back) == 2)

            server.person = owner
            mine = await _check(client, "s-own")
            assert mine["waits_for"] == "you", mine
            assert (await _yes(server.app, cookies, newest_card(server.built, "s-own").page_token))["state"] == "posted"
            assert _live(real_books)
            given.set()
            assert (await asyncio.wait_for(late_check, 15))["waits_for"] == "another person"
            assert (await asyncio.wait_for(remote_late_check, 15))["waits_for"] == "another person"
            old = newest_card(server.built, "s-late")
            remote_late = newest_card(remote.built, "s-remote-late")
            assert old.card_id not in (early.card_id, remote_old.card_id)
            assert remote_late.card_id not in (early.card_id, remote_old.card_id, old.card_id)
            assert _approval(real_books, remote_late.card_id)["status"] == "pending"
            # the Yes ended Mgr's earlier Anthropic cards with its own words; the late one and the OpenRouter one wait
            for card_id in (early.card_id, remote_old.card_id):
                ended = _approval(real_books, card_id)
                assert ended["status"] == "superseded", ended
                assert json.loads(ended["decision_json"])["text"] == GIVEN_ELSEWHERE
            assert early.state != "waits"
            assert _approval(real_books, old.card_id)["status"] == "pending" and old.state == "waits"
            assert _approval(real_books, other.card_id)["status"] == "pending" and other.state == "waits"

            status, made = await _withdraw_on_page(server.app, cookies)
            assert status == 200, made
            committed, resume = threading.Event(), threading.Event()
            method = "approve_batch" if batch else "approve"
            approve = getattr(door, method)

            def pause_after_commit(*args, **kwargs):
                result = approve(*args, **kwargs)
                committed.set()
                assert resume.wait(15)
                return result

            monkeypatch.setattr(door, method, pause_after_commit)
            token = made["link"].rsplit("/", 1)[-1]

            async def answer():
                if batch:
                    status, _, body = await _call(server.app, "POST", "/api/waiting/yes", cookies=cookies, body={
                        "csrf": cookies["erpclaw_csrf"], "cards": [{"token": token, "version": made["version"]}]})
                    assert status == 200 and json.loads(body)["results"][0]["outcome"] == "posted"
                else:
                    assert (await _yes(server.app, cookies, token))["state"] == "posted"

            answering = asyncio.create_task(answer())
            try:
                await wait_for(committed.is_set)
                assert (await _check(client, "s-fresh"))["action"] == "consent_hosted_model"
            finally:
                resume.set()
                await answering
            fresh = newest_card(server.built, "s-fresh")
            assert _approval(real_books, fresh.card_id)["status"] == "pending" and fresh.state == "waits"
            assert not _live(real_books)

            for card_id in (old.card_id, remote_late.card_id):
                ended = _approval(real_books, card_id)
                assert ended["status"] == "superseded", ended
                assert json.loads(ended["decision_json"])["text"] == ENDED
            assert (await _check(remote_client, "s-remote-late"))["waits_for"] == "another person"
            remote_new = newest_card(remote.built, "s-remote-late")
            assert remote_new.card_id != remote_late.card_id
            assert _approval(real_books, remote_new.card_id)["status"] == "pending"
            assert old.state != "waits"
            assert _approval(real_books, other.card_id)["status"] == "pending" and other.state == "waits"
            # the owner's Yes on the old card cannot make the consent live again
            status, _, payload = await _call(server.app, "POST", f"/api/cards/{old.page_token}/yes", cookies=cookies,
                                             body={"csrf": cookies["erpclaw_csrf"], "version": old.version})
            assert status == 200 and json.loads(payload.decode())["state"] != "posted", payload.decode()
            assert not _live(real_books)

            server.person = mgr
            again = await _check(client, "s-mgr")
            assert again["waits_for"] == "another person", again
            assert newest_card(server.built, "s-mgr").card_id not in (early.card_id, old.card_id, other.card_id)

    asyncio.run(scenario())


def test_a_request_already_past_the_check_finishes(real_books, monkeypatch):
    """A books call that passed the gate while the consent was live returns its answer, although the consent is
    withdrawn before the call is done; the next call gets the consent card."""
    _give_consent(real_books)
    entered, release = threading.Event(), threading.Event()
    act = door.act

    def slow_act(engine, name, *args, **kwargs):
        if name == "get_metric" and not entered.is_set():
            entered.set()
            assert release.wait(15)
        return act(engine, name, *args, **kwargs)

    monkeypatch.setattr(door, "act", slow_act)

    def withdraw():
        owner = door.person(real_books)
        card = door.act(real_books, TOOL, dict(PICK), owner)
        assert card["kind"] == "card", card
        assert door.approve(real_books, card["card_id"], card["digest"], owner)["kind"] == "posted"

    async def scenario():
        server = Server(real_books, door.person(real_books))
        async with Client(server.built.mcp_server, mode="legacy") as client:
            async def metric():
                raw = await client.session._dispatcher.send_raw_request("tools/call", {
                    "name": "get_metric", "arguments": {"metric": "receivables"}, "_meta": _meta("s-way", ANTHROPIC)
                }, {"request_id": "metric"})
                return tool_payload(CallToolResult.model_validate(raw))

            on_its_way = asyncio.ensure_future(metric())
            await wait_for(entered.is_set)
            await anyio.to_thread.run_sync(withdraw)
            assert not _live(real_books)
            release.set()
            answered = await asyncio.wait_for(on_its_way, 15)
            assert answered["kind"] == "read" and answered["data"]["value"] == "4870.00", answered
            held = await metric()
            assert held["kind"] == "card_waits" and held["action"] == "consent_hosted_model", held

    asyncio.run(scenario())


@pytest.mark.postgres_only("more than one person in one books file")
def test_the_books_page_withdraws_without_the_model(real_books, runtime_login):
    """The signed-in reviewer's waiting page lists the live consent with a button; the button's action makes the same
    card for that person, and a Yes on its page withdraws the consent. No model takes part. A browser form gets the
    card's page; a pick that is not live, a person without the right, a forged answer and no sign-in are refused,
    and nothing is withdrawn."""
    _give_consent(real_books)
    _give_consent(real_books, "openrouter", "qwen/qwen3.5-9b")
    with real_books.begin() as conn:
        administration.add_principal(conn, "Reviewer", ["approve", "post", "manage_secrets"], [_company(real_books)])
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"], [_company(real_books)])

    async def scenario(runtime):
        server = Server(runtime, door.person(runtime))
        cookies = await _sign_in(real_books, server.app, "Reviewer")
        status, _, page = await _call(server.app, "GET", "/waiting", cookies=cookies)
        assert status == 200
        page = page.decode()
        assert "Claude Sonnet 5.5 from Anthropic" in page and "Qwen3.5 9B from OpenRouter" in page
        assert "Hosted model consents recorded in your books" in page
        assert 'action="/api/consents/withdraw"' in page and ">Withdraw</button>" in page

        with real_books.connect() as conn:
            selected = live_consent(conn, _company(real_books), route_for_request(*PICK.values(), endpoint=ADDRESS))["approval_id"]
        assert f'name="consent_id" value="{selected}"' in page
        _give_consent(real_books)
        status, stale = await _withdraw_on_page(server.app, cookies, PICK | {"consent_id": selected})
        assert status == 409 and stale["code"] == "consent_not_live"
        assert _live(real_books)

        # no sign-in, a forged answer, a person without the right: nothing is made
        status, _, _ = await _call(server.app, "POST", "/api/consents/withdraw", body=dict(PICK))
        assert status == 401
        status, _, _ = await _call(server.app, "POST", "/api/consents/withdraw", cookies=cookies, body=dict(PICK))
        assert status == 403
        mgr_cookies = await _sign_in(real_books, server.app, "Mgr")
        status, _, mgr_page = await _call(server.app, "GET", "/waiting", cookies=mgr_cookies)
        assert status == 200 and "/api/consents/withdraw" not in mgr_page.decode()
        status, refused = await _withdraw_on_page(server.app, mgr_cookies)
        assert status == 409 and refused["code"] == "forbidden", refused
        assert len(server.store) == 0

        # The reviewer answers the card for a consent given by the owner.
        status, made = await _withdraw_on_page(server.app, cookies)
        assert status == 200 and made["title"] == TITLE, made
        token = made["link"].removeprefix("/a/")
        shown = await _shown(server.app, cookies, token)
        assert shown["action"] == TOOL and shown["approvable"] is True and shown["state"] == "waits"
        assert {row["label"]: row["value"] for row in shown["rows"]}["Model"] == "Claude Sonnet 5.5"
        answered = await _yes(server.app, cookies, token)
        assert answered["state"] == "posted" and answered["text"] == WITHDRAWN, answered
        assert not _live(real_books) and _live(real_books, "openrouter", "qwen/qwen3.5-9b")
        with real_books.connect() as conn:
            audit = conn.execute(select(m.audit_log).where(
                m.audit_log.c.action == "hosted_consent_withdrawn")).mappings().one()
            assert audit["actor"] == "Reviewer" and json.loads(audit["detail"]) == {"reason": "withdrawn"}
            assert audit["approval_id"] == server.store.by_token(token, utcnow()).card_id

        # the same pick again is not live; the page lists only the other consent now
        status, refused = await _withdraw_on_page(server.app, cookies)
        assert status == 409 and refused["code"] == "consent_not_live", refused
        assert refused["text"] == ("No consent for Claude Sonnet 5.5 from Anthropic is live in these books, so there "
                                   "is nothing to withdraw."), refused
        status, _, page = await _call(server.app, "GET", "/waiting", cookies=cookies)
        assert "Claude Sonnet 5.5 from Anthropic" not in page.decode() and "Qwen3.5 9B" in page.decode()

        # a browser form gets the card's page; a refused one gets the waiting page and its line
        status, headers, _ = await _call(
            server.app, "POST", "/api/consents/withdraw", cookies=cookies, accept="text/html",
            form={"csrf": cookies["erpclaw_csrf"], **PICK})
        location = _header(headers, "location")
        assert status == 303 and location == "/waiting?answer=not_withdrawn", headers
        status, _, refused_page = await _call(server.app, "GET", location, cookies=cookies)
        assert status == 200 and b"The consent was not withdrawn. Nothing was changed." in refused_page
        status, headers, _ = await _call(
            server.app, "POST", "/api/consents/withdraw", cookies=cookies, accept="text/html",
            form={"csrf": cookies["erpclaw_csrf"], "provider": "openrouter", "model": "qwen/qwen3.5-9b"})
        location = _header(headers, "location")
        assert status == 303 and location.startswith("/a/"), headers
        browser_card = server.store.by_token(location.removeprefix("/a/"), utcnow())
        assert browser_card.action == TOOL and browser_card.state == "waits"
        assert _live(real_books, "openrouter", "qwen/qwen3.5-9b")  # a card is no withdrawal

    runtime = db.make_engine(runtime_login)
    try:
        asyncio.run(scenario(runtime))
    finally:
        runtime.dispose()


@pytest.mark.postgres_only("more than one person in one books file")
def test_without_view_only_a_person_who_may_withdraw_reads_only_the_withdrawal_card(real_books, runtime_login):
    """A person who holds the rights to withdraw and not `view` reads the withdrawal card, on the page and as JSON,
    and no other card. A person who lacks one of those rights reads neither."""
    _give_consent(real_books)
    with real_books.begin() as conn:
        administration.add_principal(conn, "Reviewer", ["approve", "post", "manage_secrets"], [_company(real_books)])
        administration.add_principal(conn, "Clerk", ["approve", "post"], [_company(real_books)])

    async def scenario(runtime):
        owner = door.person(runtime)
        server = Server(runtime, owner)
        withdrawal = door.act(runtime, TOOL, dict(PICK), owner)
        other = door.act(runtime, "add_person", {"name": "Nia", "role": "manager"}, owner)
        assert withdrawal["kind"] == "card" and other["kind"] == "card", (withdrawal, other)
        tokens = [server.store.add(card_result=result, preparer=owner, conversation_id=f"view-{number}",
                                   valid_for=600).page_token
                  for number, result in enumerate((withdrawal, other))]
        for name, expected in (("Reviewer", [200, 404]), ("Clerk", [404, 404])):
            cookies = await _sign_in(real_books, server.app, name)
            for path in ("/a/{}", "/api/cards/{}"):
                statuses = [(await _call(server.app, "GET", path.format(token), cookies=cookies))[0]
                            for token in tokens]
                assert statuses == expected, (name, path)

    runtime = db.make_engine(runtime_login)
    try:
        asyncio.run(scenario(runtime))
    finally:
        runtime.dispose()


@pytest.mark.postgres_only("more than one person in one books file")
@pytest.mark.parametrize("code, line", [
    ("forbidden", "Only a person who may approve a hosted model consent may withdraw one. Nothing was changed."),
    ("upgrade_needed", "Update these books before withdrawing a hosted model consent. Nothing was changed."),
])
def test_the_page_says_why_a_withdrawal_was_not_made(real_books, runtime_login, code, line):
    """A browser form that is refused for a missing right, or on books without the withdrawal function, gets a
    waiting page line that says so; nothing is withdrawn."""
    _give_consent(real_books)
    with real_books.begin() as conn:
        rights = ["view", "approve", "post"] + ([] if code == "forbidden" else ["manage_secrets"])
        administration.add_principal(conn, "Reviewer", rights, [_company(real_books)])
        if code == "upgrade_needed":
            conn.exec_driver_sql("DROP FUNCTION erpclaw_hosted_consent_withdraw(text)")

    async def scenario(runtime):
        server = Server(runtime, door.person(runtime))
        cookies = await _sign_in(real_books, server.app, "Reviewer")
        status, headers, _ = await _call(server.app, "POST", "/api/consents/withdraw", cookies=cookies,
                                         accept="text/html", form={"csrf": cookies["erpclaw_csrf"], **PICK})
        location = _header(headers, "location")
        assert status == 303 and location.startswith("/waiting?answer="), headers
        status, _, page = await _call(server.app, "GET", location, cookies=cookies)
        assert status == 200 and line.encode() in page
        assert len(server.store) == 0 and _live(real_books)

    runtime = db.make_engine(runtime_login)
    try:
        asyncio.run(scenario(runtime))
    finally:
        runtime.dispose()


@pytest.mark.parametrize("entry", ["model", "page"])
def test_withdraw_before_company_setup(monkeypatch, entry):
    from conftest import drop_everything, empty_books
    from erpclaw_core import setup

    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    engine = empty_books()
    try:
        setup.create_own_books(engine)

        async def withdraw():
            server = Server(engine, door.person(engine))
            cookies = await _sign_in(engine, server.app, "owner")
            if entry == "model":
                notes = Notes()
                async with Client(server.built.mcp_server, mode="legacy", message_handler=notes) as client:
                    assert TOOL not in [tool.name for tool in (await client.list_tools()).tools]
                    _give_consent(engine)
                    checking = asyncio.create_task(_check(client, "s-setup"))
                    await wait_for(lambda: any(getattr(n, "method", "") == "notifications/tools/list_changed"
                                               for n in notes.items))
                    assert TOOL in [tool.name for tool in (await client.list_tools()).tools]
                    assert await checking == LIVE
                    waiting = tool_payload(await client.call_tool(TOOL, PICK, meta=_meta("s-setup", ANTHROPIC)))
                    assert waiting["action"] == TOOL
                    token = newest_card(server.built, "s-setup").page_token
            else:
                _give_consent(engine)
                status, _, page = await _call(server.app, "GET", "/waiting", cookies=cookies)
                assert status == 200 and b"/api/consents/withdraw" in page
                status, made = await _withdraw_on_page(server.app, cookies)
                assert status == 200, made
                token = made["link"].rsplit("/", 1)[-1]
            assert (await _yes(server.app, cookies, token))["state"] == "posted"
            assert not _live(engine)

        asyncio.run(withdraw())
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.mark.parametrize("mark", [DEMO_MARK, EVAL_MARK], ids=["demo", "test"])
def test_signed_in_demo_withdrawal_describes_the_demo_check(engine, mark):
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    db.mark_demo(engine, mark)
    _give_consent(engine)

    async def scenario():
        server = Server(engine, door.person(engine))
        cookies = await _sign_in(engine, server.app, "owner")
        status, _, page = await _call(server.app, "GET", "/waiting", cookies=cookies)
        assert status == 200 and b"Hosted model consents recorded in your books" in page
        status, made = await _withdraw_on_page(server.app, cookies)
        assert status == 200
        token = made["link"].rsplit("/", 1)[-1]
        shown = await _shown(server.app, cookies, token)
        assert "These test or demo books skip the hosted model consent check." in [
            line["text"] for line in shown["books"]]
        answered = await _yes(server.app, cookies, token)
        assert answered["text"] == "Withdrawn. These test or demo books skip the hosted model consent check."
        assert not _live(engine)
        async with Client(server.built.mcp_server, mode="legacy") as client:
            assert await _check(client, "s-demo") == LIVE

    asyncio.run(scenario())


def test_open_page_cannot_prepare_or_answer_a_withdrawal(engine):
    owner = door.person(engine)
    _give_consent(engine)
    built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
    prepared = door.act(engine, TOOL, PICK, owner)
    card = built.store.add(card_result=prepared, preparer=owner, conversation_id="model",
                           valid_for=approvals.VALID_FOR)

    async def opened():
        status, _, page = await asgi_full(built.app, "GET", "/waiting")
        assert status == 200 and b"/api/consents/withdraw" not in page
        status, _, _ = await asgi_full(built.app, "POST", "/api/consents/withdraw", PICK)
        assert status == 401
        status, _, _ = await asgi_full(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                       {"version": card.version})
        assert status == 401
        status, _, response = await asgi_full(built.app, "POST", "/api/waiting/yes",
                                               {"cards": [{"token": card.page_token, "version": card.version}]})
        assert status == 200 and json.loads(response)["results"][0]["outcome"] == "refused"
        assert _live(engine) and _approval(engine, card.card_id)["status"] == "pending"

    asyncio.run(opened())


def test_chat_turn_after_withdrawal_sends_no_provider_request(tmp_path):
    from tests.chatside.test_consent_check import _World

    world = _World(tmp_path, "withdraw", [{"text": "Hello."}])
    try:
        seen = set()
        world.send("Hello")
        token, _ = world.consent_card(seen)
        assert world.page.answer(token, "yes")["state"] == "posted"
        assert world.chat.wait_idle(world.sid, 120)
        before = world.sent()
        assert len(before) == 1

        status, _, body = world.page._call("POST", "/api/consents/withdraw", {
            "provider": "mock", "model": "mock-small", "csrf": world.page.cookies["erpclaw_csrf"]}, world.page.cookies)
        assert status == 200
        assert world.page.answer(json.loads(body)["link"].rsplit("/", 1)[1], "yes")["state"] == "posted"
        world.send("Please check again")
        next_token, _ = world.consent_card(seen)
        assert next_token != token and world.sent() == before
        assert world.page.answer(next_token, "no")["state"] == "declined"
        assert world.chat.wait_idle(world.sid, 120)
        assert world.sent() == before
    finally:
        world.stop()
