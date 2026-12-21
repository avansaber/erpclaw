"""A consent answered Yes on the page inside the same tool call lets that
call go on.

On books with no test mark, a call whose route has no live consent waits
for the page answer on the consent card. When the answer is Yes, the same
call runs the action it asked for at once and returns that action's result
alone; the consent stands in the approval record. A No ends the call with
the decline outcome and the action never runs. A person who may not approve
the consent gets the waits-for-another-person answer at once.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import live_consent, route_for_request
from test_books_server_helpers import (Elicitation, build_open, newest_card,
                                       tool_payload, wait_for)
from test_books_server_route_consent import (ADDRESS, _call, _company_id, _route_meta,
                                             _sign_in_owner, _unmark)

ROUTE = "anthropic/claude-sonnet-5-5"


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


async def _answer_on_page(app, cookies, token, word):
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    shown = json.loads(payload.decode())
    status, _, payload = await _call(
        app, "POST", f"/api/cards/{token}/{word}",
        {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


async def _yes_on_page(app, cookies, token):
    answered = await _answer_on_page(app, cookies, token, "yes")
    assert answered["state"] == "posted", answered
    return answered


def test_a_same_call_consent_yes_runs_the_read(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-continue-read", ROUTE)))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-continue-read")
            assert card is not None and card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            await _yes_on_page(built.app, cookies, card.page_token)
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "read", out
        assert out["data"]["value"] == "4870.00", out
        assert "consent" not in json.dumps(out), out
        assert len(elicit.requests) == 1
        with real_books.connect() as conn:
            consent = live_consent(conn, _company_id(real_books),
                                   route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent is not None

    asyncio.run(scenario())


def test_a_same_call_consent_yes_runs_the_write(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Continued Customer"},
                meta=_route_meta("s-continue-write", ROUTE)))
            await wait_for(lambda: elicit.requests)
            consent_card = newest_card(built, "s-continue-write")
            assert consent_card is not None
            assert consent_card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            await _yes_on_page(built.app, cookies, consent_card.page_token)
            # The call goes on at once: the write makes its own card and asks
            # for its own page answer before the call returns.
            await wait_for(lambda: len(elicit.requests) >= 2 or task.done())
            assert len(elicit.requests) == 2
            write_card = newest_card(built, "s-continue-write")
            assert write_card is not None and write_card.action == "add_customer"
            assert write_card.page_token != consent_card.page_token
            await _yes_on_page(built.app, cookies, write_card.page_token)
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "posted", out
        assert out["action"] == "add_customer", out
        with real_books.connect() as conn:
            consent = live_consent(conn, _company_id(real_books),
                                   route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent is not None

    asyncio.run(scenario())


def test_a_consent_decline_runs_nothing(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-consent-decline", ROUTE)))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-consent-decline")
            assert card is not None and card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            answered = await _answer_on_page(built.app, cookies, card.page_token, "no")
            assert answered["state"] == "declined", answered
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "declined", out
        assert out["action"] == "consent_hosted_model", out
        assert "4870" not in json.dumps(out), out
        assert len(elicit.requests) == 1
        with real_books.connect() as conn:
            assert live_consent(conn, _company_id(real_books),
                                route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)) is None

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_another_persons_consent_waits(real_books):
    with real_books.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"],
                                     [company])

    async def scenario():
        mgr = door.person(real_books, "Mgr")
        built = build_open(real_books, mgr, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-consent-another", ROUTE)))
        assert out == {"kind": "card_waits", "action": "consent_hosted_model",
                       "waits_for": "another person",
                       "text": "The card is ready. It waits for a person who may approve it."}, out
        assert "4870" not in json.dumps(out), out
        assert elicit.requests == []
        with real_books.connect() as conn:
            assert live_consent(conn, _company_id(real_books),
                                route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)) is None

    asyncio.run(scenario())
