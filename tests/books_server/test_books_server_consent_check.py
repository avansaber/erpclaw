"""The chat program's consent check before each model request, and the gate's consent answer to the model.

The chat program asks the books server, before every request to a model's provider, whether a live consent covers
the request's route (``check_consent``, through its own connection, with the route in the request data as for every
books call). The answer is one of three: live, the route's consent card, or that the card waits for another person.
It holds no books data, and the tool is never offered to the model. The check runs the books gate's own code, so
the consent rules stay in one place: marked books need no card and no check, a request that names no route gets
``route_unknown``, and the gate stays as the second line with the same refusals.

The gate's consent answer to the model holds no page link and no page token: the person gets the card from the chat
program's own check, which may hold the link (for ``erpclaw run``, which prints it for the person).

The consent card may show before setup is done: on a company still in setup the check makes the card, a Yes
records the consent, and it still counts once setup is done.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from conftest import drop_everything, empty_books
from mcp import Client
from mcp.types import ErrorData
from sqlalchemy import select

from erpclaw_core import administration, door, setup
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import consent_matches_route, live_consent, route_for_request
from test_books_server_consent_cards import _approve, _consent_cards
from test_books_server_helpers import Elicitation, build_open, newest_card, tool_payload, wait_for
from test_books_server_route_consent import (ADDRESS, _approve_on_page, _call, _company_id, _route_meta,
                                             _sign_in_owner, _unmark)

CHECK = "check_consent"
ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"
OPENROUTER_ROUTE = "openrouter/qwen/qwen3.5-9b"
LIVE = {"kind": "consent", "consent": "live"}
BOOKS_DATA = ("Stark", "USD", "4870", "3170", "INV-", "Acme")
SETUP_FIELDS = {"name": "Stark Manufacturing", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"}


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


async def _check(client, session: str, route: str | None) -> dict:
    return tool_payload(await client.call_tool(CHECK, {}, meta=_route_meta(session, route)))


async def _metric(client, session: str, route: str | None) -> dict:
    return tool_payload(await client.call_tool(
        "get_metric", {"metric": "receivables"}, meta=_route_meta(session, route)))


def _no_books_data(*answers: dict) -> None:
    for answer in answers:
        blob = json.dumps(answer)
        assert not any(value in blob for value in BOOKS_DATA), answer


def _no_page_link(answer: dict, card) -> None:
    blob = json.dumps(answer)
    assert "link" not in answer and "/a/" not in blob and card.page_token not in blob, answer
    assert card.card_id not in blob and card.digest not in blob, answer


async def _decline_on_page(app, cookies, token) -> dict:
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    shown = json.loads(payload.decode())
    status, _, payload = await _call(
        app, "POST", f"/api/cards/{token}/no",
        {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


@pytest.mark.postgres_only("roles and grants")
def test_the_consent_check_answers_live_or_the_card_and_sends_no_books_data(real_books):
    """The check's three answers, each without books data: the card (with its link for a chat program that cannot
    show one), live after a Yes on the card it showed, and "another person" for a person who may not approve it.
    A No on the card is no consent. A request that names no route is refused. The gate stays the second line."""
    with real_books.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"], [company])

    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)

        # A chat program that cannot show a link (the private server of one run): the card's link is for it to
        # give the person; the card is made once.
        async with Client(built.mcp_server, mode="legacy") as client:
            offered = [tool.name for tool in (await client.list_tools()).tools]
            assert CHECK not in offered, offered
            first = await _check(client, "s-check", ANTHROPIC_ROUTE)
            assert first["kind"] == "card_waits" and first["action"] == "consent_hosted_model", first
            assert first["waits_for"] == "you", first
            (card,) = _consent_cards(built, "s-check")
            assert first["link"] == f"http://127.0.0.1:8001/a/{card.page_token}"
            assert await _check(client, "s-check", ANTHROPIC_ROUTE) == first
            assert len(_consent_cards(built, "s-check")) == 1
            # The gate, the second line, still holds back the books with the same card.
            held = await _metric(client, "s-check", ANTHROPIC_ROUTE)
            assert held["kind"] == "card_waits" and held["action"] == "consent_hosted_model", held
            assert len(_consent_cards(built, "s-check")) == 1
            # A request that names no route: nothing is checked and no card is made.
            unknown = await _check(client, "s-check", None)
            assert unknown["kind"] == "refusal" and unknown["code"] == "route_unknown", unknown
            assert len(_consent_cards(built, "s-check")) == 1
            _no_books_data(first, held, unknown)

        # A chat program that shows links: the check asks it to show the card and waits for the answer on the
        # page; after the Yes the check answers live, and the request that waited may go.
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            waiting = asyncio.ensure_future(_check(client, "s-check", ANTHROPIC_ROUTE))
            await wait_for(lambda: elicit.requests)
            assert elicit.requests[0].url == f"http://127.0.0.1:8001/a/{card.page_token}"
            assert not waiting.done()
            await _approve_on_page(built.app, cookies, card.page_token)
            assert await asyncio.wait_for(waiting, 15) == LIVE
            # Live now: the next check answers at once, with no card and no link request.
            assert await _check(client, "s-check", ANTHROPIC_ROUTE) == LIVE
            assert len(elicit.requests) == 1
            # The gate lets the books answer this route, as before.
            reads = await _metric(client, "s-check", ANTHROPIC_ROUTE)
            assert reads["kind"] == "read" and reads["data"]["value"] == "4870.00", reads

            # Another route of the same conversation needs its own consent: a No on its card is no consent.
            other = asyncio.ensure_future(_check(client, "s-check", OPENROUTER_ROUTE))
            await wait_for(lambda: len(elicit.requests) == 2)
            refused = newest_card(built, "s-check")
            assert refused.action == "consent_hosted_model" and refused.card_id != card.card_id
            await _decline_on_page(built.app, cookies, refused.page_token)
            declined = await asyncio.wait_for(other, 15)
            assert declined["kind"] == "declined" and declined["action"] == "consent_hosted_model", declined
            _no_books_data(declined)

        # A person who may not approve a consent: "another person", with no link, and nothing goes.
        mgr = build_open(real_books, door.person(real_books, "Mgr"), open_page=False)
        async with Client(mgr.mcp_server, mode="legacy", elicitation_callback=Elicitation("accept")) as client:
            theirs = await _check(client, "s-mgr", OPENROUTER_ROUTE)
            assert theirs == {"kind": "card_waits", "action": "consent_hosted_model",
                              "waits_for": "another person",
                              "text": "The card is ready. It waits for a person who may approve it."}
            # The Anthropic route is live for the books: the check says so to every person.
            assert await _check(client, "s-mgr", ANTHROPIC_ROUTE) == LIVE

    asyncio.run(scenario())
    route = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
    with real_books.connect() as conn:
        assert consent_matches_route(live_consent(conn, _company_id(real_books), route), route)
        other = route_for_request("openrouter", "qwen/qwen3.5-9b", endpoint=ADDRESS)
        assert not consent_matches_route(live_consent(conn, _company_id(real_books), other), other)


def test_the_consent_check_needs_no_card_on_marked_books(engine):
    """Books with the test or demo mark: the check answers live for every route, the unknown one too, as the
    gate lets them through, and no card is made."""
    assert door.books_marked(engine) is True

    async def scenario():
        built = build_open(engine, door.person(engine), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            for route in (ANTHROPIC_ROUTE, OPENROUTER_ROUTE, None):
                assert await _check(client, "s-marked", route) == LIVE
            reads = await _metric(client, "s-marked", ANTHROPIC_ROUTE)
            assert reads["kind"] == "read", reads
        assert len(built.store) == 0

    asyncio.run(scenario())


async def _refuse_link(ctx, params):
    """A chat program that announced link requests and then refuses one."""
    return ErrorData(code=-32600, message="no link here")


def test_the_gate_gives_the_model_no_page_link_for_a_consent_card(real_books):
    """Wherever the chat program cannot show the card, the gate answers the model that the card waits for the
    person, with no page link and no page token: a chat side without link requests, one that refuses the link
    request, link requests switched off, and the status tool. The card is the same one the check shows."""
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = await _metric(client, "s-nolink", ANTHROPIC_ROUTE)
            assert out["kind"] == "card_waits" and out["action"] == "consent_hosted_model", out
            assert out["waits_for"] == "you", out
            (card,) = _consent_cards(built, "s-nolink")
            _no_page_link(out, card)
            status = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=_route_meta("s-nolink", ANTHROPIC_ROUTE)))
            assert status == out
            # The chat program's own check gets the link, for the person.
            given = await _check(client, "s-nolink", ANTHROPIC_ROUTE)
            assert given["link"].endswith(f"/a/{card.page_token}"), given

        async with Client(built.mcp_server, mode="legacy", elicitation_callback=_refuse_link) as client:
            refused = await _metric(client, "s-refused", ANTHROPIC_ROUTE)
            assert refused["kind"] == "card_waits" and refused["waits_for"] == "you", refused
            (card,) = _consent_cards(built, "s-refused")
            _no_page_link(refused, card)

        off = build_open(real_books, owner, open_page=False, link_request="off")
        async with Client(off.mcp_server, mode="legacy", elicitation_callback=Elicitation("accept")) as client:
            quiet = await _metric(client, "s-off", ANTHROPIC_ROUTE)
            assert quiet["kind"] == "card_waits" and quiet["waits_for"] == "you", quiet
            (card,) = _consent_cards(off, "s-off")
            _no_page_link(quiet, card)
        _no_books_data(out, refused, quiet)

    asyncio.run(scenario())


def test_the_consent_card_shows_before_setup(monkeypatch):
    """Own books whose company is still in setup: the check makes the consent card, a Yes on its page records the
    consent, and the consent still covers the route once setup is done."""
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        assert door.books_marked(eng) is False

        async def scenario():
            owner = door.person(eng)
            built = build_open(eng, owner, open_page=False)
            cookies = await _sign_in_owner(eng, built.app)
            elicit = Elicitation("accept")
            async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
                waiting = asyncio.ensure_future(_check(client, "s-before", ANTHROPIC_ROUTE))
                await wait_for(lambda: elicit.requests)
                card = newest_card(built, "s-before")
                assert card.action == "consent_hosted_model"
                await _approve_on_page(built.app, cookies, card.page_token)
                assert await asyncio.wait_for(waiting, 15) == LIVE

                setting_up = asyncio.ensure_future(client.call_tool(
                    "set_up_company", dict(SETUP_FIELDS), meta=_route_meta("s-before", ANTHROPIC_ROUTE)))
                await wait_for(lambda: len(elicit.requests) == 2)
                setup_card = newest_card(built, "s-before")
                assert setup_card.action == "set_up_company"
                assert (await _approve(built.app, cookies, setup_card.page_token))["state"] == "posted"
                assert tool_payload(await asyncio.wait_for(setting_up, 15))["kind"] == "posted"

                # Set up now: the consent given before setup still counts, for the check and the gate.
                assert await _check(client, "s-after", ANTHROPIC_ROUTE) == LIVE
                reads = await _metric(client, "s-after", ANTHROPIC_ROUTE)
                assert reads["kind"] == "read", reads
            async with Client(built.mcp_server, mode="legacy") as client:
                other = await _check(client, "s-after", OPENROUTER_ROUTE)
                assert other["kind"] == "card_waits" and other["action"] == "consent_hosted_model", other

        asyncio.run(scenario())
        with eng.connect() as conn:
            status = conn.execute(select(m.company.c.status)).scalar_one()
            route = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
            assert status == "ready"
            assert consent_matches_route(live_consent(conn, _company_id(eng), route), route)
    finally:
        drop_everything(eng)
        eng.dispose()
