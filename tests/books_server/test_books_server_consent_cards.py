"""The hosted-model consent, fixed.

Every consent card leads with the decided paragraph, with the route's
model and provider filled in by code; Muse keeps its own facts below it.
A request that names no model is refused (``route_unknown``) with no
consent card and no data; a model change in a session needs the new route's
own consent. The handshake text holds no books data on books without the
demo mark. ``get_approval_status`` checks the consent first. The
consent card waits for "another person" when the person may not approve it,
and never ends a card that waits in the same conversation. Marked books (the
customer instance) do not change.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_books_server import text as text_mod
from erpclaw_core import administration, approvals, dialect, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.hosted_consent import (TEXT, consent_matches_route, live_consent,
                                          route_for_request, route_is_unknown)
from erpclaw_core.plugins import REGISTRY
from test_books_server_helpers import build_open, conv_id, meta, tool_payload
from test_books_server_route_consent import (ADDRESS, _call, _company_id, _route_meta,
                                             _sign_in_owner, _unmark)

MUSE_ROUTE = "muse/muse-spark-1.3"
ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"
OPENROUTER_ROUTE = "openrouter/qwen/qwen3.5-9b"
PLACEHOLDER_HOST = "models.example.invalid"
BOOKS_DATA = ("Stark", "USD", "4870", "3170", "INV-")

ANTHROPIC_PARAGRAPH = [
    "To answer you, Claude Sonnet 5.5 from Anthropic reads the parts of your books that each "
    "question needs: names, amounts, dates and documents. That data goes to Anthropic, and its "
    "own terms apply to it.",
    "Nothing goes to Anthropic until you approve: not what you type, not a photo or file you add, and not your "
    "books' answers to Claude Sonnet 5.5. The chat page, the full-screen chat, and the erpclaw run, mini and acp "
    "commands all check for your approval before every request."]
MUSE_PARAGRAPH = [
    "To answer you, muse-spark-1.3 from Meta reads the parts of your books that each question "
    "needs: names, amounts, dates and documents. That data goes to Meta, and its own terms "
    "apply to it.",
    "Nothing goes to Meta until you approve: not what you type, not a photo or file you add, and not your books' "
    "answers to muse-spark-1.3. The chat page, the full-screen chat, and the erpclaw run, mini and acp commands all "
    "check for your approval before every request."]


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


async def _metric(client, session, route):
    return tool_payload(await client.call_tool(
        "get_metric", {"metric": "receivables"}, meta=_route_meta(session, route)))


async def _approve(app, cookies, token) -> dict:
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    shown = json.loads(payload.decode())
    status, _, payload = await _call(
        app, "POST", f"/api/cards/{token}/yes",
        {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


def _token(built, session: str, route: str | None = None) -> str:
    """The page token of the consent card that waits in this conversation, for the route when one is named. The
    gate's answer to the model holds no link, so the test reads the card the person is shown."""
    waiting = [c for c in _consent_cards(built, session) if c.state == "waits"]
    if route is not None:
        provider, model = route.split("/", 1)
        waiting = [c for c in waiting
                   if (c.card["fields"]["provider"], c.card["fields"]["model_id"]) == (provider, model)]
    (card,) = waiting
    return card.page_token


def _approval_status(engine, card_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(m.approval.c.id == card_id)).scalar_one()


def _consent_cards(built, session):
    return [c for c in built.store._cards.values()
            if c.action == "consent_hosted_model" and c.conversation_id == conv_id(session)]


# --- the card's words ------------------------------------------------------


@pytest.mark.parametrize("route,first", [(ANTHROPIC_ROUTE, ANTHROPIC_PARAGRAPH), (MUSE_ROUTE, MUSE_PARAGRAPH)])
def test_every_consent_card_leads_with_the_decided_paragraph(real_books, route, first):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = await _metric(client, "s-words", route)
        assert out["kind"] == "card_waits" and out["action"] == "consent_hosted_model", out
        (card,) = _consent_cards(built, "s-words")
        books = [entry["text"] for entry in card.card["books"]]
        assert books[:2] == first
        assert not any(PLACEHOLDER_HOST in entry for entry in books)
        assert TEXT["unreviewed"] not in books
        if route == MUSE_ROUTE:
            assert books[2:] == [TEXT[k] for k in ("recipient", "sharing", "standard_training", "third_party",
                                                   "photo", "guard", "undo", "withdraw", "private",
                                                   "unknown_retention")]
            assert ["Details", "api.meta.ai, muse-spark-1.3, muse"] in [
                [row["label"], row["value"]] for row in card.card["rows"]]
        else:
            assert books[2:] == [TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private",
                                                   "unknown_retention")]

    asyncio.run(scenario())


def test_a_non_muse_consent_card_never_shows_the_placeholder_host(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            await _metric(client, "s-host", ANTHROPIC_ROUTE)
        (card,) = _consent_cards(built, "s-host")
        assert PLACEHOLDER_HOST not in json.dumps(card.card)

    asyncio.run(scenario())


# --- the route the chat program sends ----------------------------------------


def test_the_unknown_route_is_never_made_or_accepted(engine):
    unknown = route_for_request(None, None)
    assert route_is_unknown(unknown)
    assert route_is_unknown(route_for_request("anthropic", ""))
    assert not route_is_unknown(route_for_request("anthropic", "claude-sonnet-5-5"))
    assert not consent_matches_route(dict(unknown, status="live"), unknown)
    with pytest.raises(Refusal) as refused:
        approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(unknown))
    assert refused.value.code == "consent_unavailable"


@pytest.mark.parametrize("tool,args", [("get_metric", {"metric": "receivables"}),
                                       ("get_approval_status", {}),
                                       ("add_customer", {"name": "No Route Customer"})])
def test_a_request_with_no_route_gets_route_unknown_and_nothing_else(real_books, tool, args):
    with real_books.connect() as conn:
        before = conn.execute(select(m.approval.c.id)).scalars().all()

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(tool, dict(args), meta=meta("s-none")))
        assert out == {"kind": "refusal", "action": tool, "code": "route_unknown", "field": None,
                       "text": "The chat program did not name its model, so the books cannot answer.",
                       "choices": [], "next_action": None}
        assert len(built.store) == 0

    asyncio.run(scenario())
    with real_books.connect() as conn:
        assert conn.execute(select(m.approval.c.id)).scalars().all() == before


def test_a_model_change_in_a_session_needs_the_new_routes_own_consent(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            first = await _metric(client, "s-switch", ANTHROPIC_ROUTE)
            cookies = await _sign_in_owner(real_books, built.app)
            assert (await _approve(built.app, cookies, _token(built, "s-switch")))["state"] == "posted"
            reads = await _metric(client, "s-switch", ANTHROPIC_ROUTE)
            assert reads["kind"] == "read" and reads["data"]["value"] == "4870.00", reads
            switched = await _metric(client, "s-switch", OPENROUTER_ROUTE)
            assert switched["kind"] == "card_waits", switched
            assert switched["action"] == "consent_hosted_model" and "link" not in switched
            assert not any(secret in json.dumps(switched) for secret in BOOKS_DATA)
            newest = [c for c in _consent_cards(built, "s-switch") if c.state == "waits"]
            assert [(c.card["fields"]["provider"], c.card["fields"]["model_id"]) for c in newest] == [
                ("openrouter", "qwen/qwen3.5-9b")]
            back = await _metric(client, "s-switch", ANTHROPIC_ROUTE)
            assert back["kind"] == "read", back
        with real_books.connect() as conn:
            consent = live_consent(conn, _company_id(real_books), route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent_matches_route(consent, route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert not consent_matches_route(consent, route_for_request("openrouter", "qwen/qwen3.5-9b", endpoint=ADDRESS))

    asyncio.run(scenario())


# --- the handshake ---------------------------------------------------------


def test_the_handshake_on_real_books_holds_no_books_data(real_books):
    # the tools, the role in general words and, on file books, the one-person line: no value of the books
    general = text_mod.TOOLS + " " + text_mod.ROLE_GENERAL
    if dialect.is_sqlite(real_books):
        general += " " + text_mod.ONE_PERSON
    assert text_mod.build(real_books) == general

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            said = client.instructions
        assert said == general
        info = door.books(real_books)
        for value in (info["company"], info["currency"], info["today"], *BOOKS_DATA):
            assert value not in said

    asyncio.run(scenario())


def test_the_handshake_on_marked_books_keeps_todays_text(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    expected = ("Books of Stark Manufacturing. Currency: USD. Books date: 2026-11-15. "
                "A read tool answers at once. A change tool prepares a card, "
                "and a signed-in person answers it on the card page.")
    assert door.books_marked(engine) is True
    one_person = " " + text_mod.ONE_PERSON if dialect.is_sqlite(engine) else ""
    assert text_mod.build(engine) == expected + " " + text_mod.ROLE_GENERAL + one_person

    async def scenario():
        built = build_open(engine, door.person(engine), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert client.instructions == (expected + " " + text_mod.ROLE_OF_PERSON.format(
                who="owner", role="owner", sentence=administration.ROLE_SENTENCE["owner"]) + one_person)
            out = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-marked")))
            assert out == {"kind": "card_status", "status": "none"}
            none = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-marked")))
            assert none["kind"] == "read", none
        assert len(built.store) == 0

    asyncio.run(scenario())


# --- get_approval_status --------------------------------------------------------


def test_the_status_tool_checks_the_consent_first(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=_route_meta("s-status", ANTHROPIC_ROUTE)))
            assert out["kind"] == "card_waits" and out["action"] == "consent_hosted_model", out
            assert out["waits_for"] == "you" and "link" not in out
            again = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=_route_meta("s-status", ANTHROPIC_ROUTE)))
            assert again == out
            assert len(_consent_cards(built, "s-status")) == 1
            cookies = await _sign_in_owner(real_books, built.app)
            assert (await _approve(built.app, cookies, _token(built, "s-status")))["state"] == "posted"
            status = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=_route_meta("s-status", ANTHROPIC_ROUTE)))
            assert status["kind"] == "card_status" and status["status"] == "answered", status
            assert status["outcome"]["kind"] == "posted"

    asyncio.run(scenario())


# --- the consent card's wait ------------------------------------------------------


@pytest.mark.postgres_only("roles and grants")
def test_a_person_who_may_not_approve_waits_for_another_person(real_books):
    with real_books.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"], [company])

    async def scenario():
        mgr = door.person(real_books, "Mgr")
        built = build_open(real_books, mgr, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = await _metric(client, "s-mgr", MUSE_ROUTE)
            assert out == {"kind": "card_waits", "action": "consent_hosted_model",
                           "waits_for": "another person",
                           "text": "The card is ready. It waits for a person who may approve it."}
            again = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=_route_meta("s-mgr", MUSE_ROUTE)))
            assert again == out
        assert len(_consent_cards(built, "s-mgr")) == 1
        owner_built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(owner_built.mcp_server, mode="legacy") as client:
            mine = await _metric(client, "s-owner", MUSE_ROUTE)
        assert mine["waits_for"] == "you" and "link" not in mine

    asyncio.run(scenario())


def test_the_consent_card_never_ends_a_card_that_waits_in_the_conversation(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            first = await _metric(client, "s-both", ANTHROPIC_ROUTE)
            cookies = await _sign_in_owner(real_books, built.app)
            assert (await _approve(built.app, cookies, _token(built, "s-both")))["state"] == "posted"
            change = tool_payload(await client.call_tool(
                "add_customer", {"name": "Both Wait Customer"},
                meta=_route_meta("s-both", ANTHROPIC_ROUTE)))
            assert change["kind"] == "card_waits" and change["action"] == "add_customer", change
            consent = await _metric(client, "s-both", OPENROUTER_ROUTE)
            assert consent["kind"] == "card_waits" and consent["action"] == "consent_hosted_model"
            assert "link" not in consent and change["link"]
            waiting = {c.action: c for c in built.store._cards.values()
                       if c.conversation_id == conv_id("s-both") and c.state == "waits"}
            assert set(waiting) == {"add_customer", "consent_hosted_model"}
            for card in waiting.values():
                assert _approval_status(real_books, card.card_id) == "pending"
            assert (await _approve(built.app, cookies, change["link"].rsplit("/a/", 1)[1]))["state"] == "posted"
            assert _approval_status(real_books, waiting["consent_hosted_model"].card_id) == "pending"
            assert waiting["consent_hosted_model"].state == "waits"
            # Approving this second route waits on one live consent per company and route.

    asyncio.run(scenario())
