"""The consent card for a hosted model goes through
the link request like any other card.

On real books (no test or demo mark), the first books call of a route with no
live consent makes the consent card. When the chat side announced URL requests
(and link requests are on), the server asks it to show the link and the tool
call waits for the answer on the page; the tool result holds no link and no
token. The fallback stays for a chat side that cannot take a link request:
card_waits with waits_for "you" and the link. After the owner approves the
consent card, the waiting call returns the consent's posted outcome, and the
next books call of that route goes on; another route gets its own consent
card. Marked books need no consent.
"""
from __future__ import annotations

import asyncio
import json

from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import TEXT
from test_books_server_helpers import (Elicitation, Notes, build_open, meta,
                                       newest_card, tool_payload, wait_for)
from test_books_server_route_consent import (_approve_on_page, _route_meta,
                                            _sign_in_owner, _unmark)

MUSE_ROUTE = "muse/muse-spark-1.3"
ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"


def _token_from_url(url: str) -> str:
    return url.rsplit("/a/", 1)[1]


async def _completions(notes):
    await wait_for(lambda: [item for item in notes.items
                            if getattr(item, "method", "") == "notifications/elicitation/complete"])
    return [item for item in notes.items
            if getattr(item, "method", "") == "notifications/elicitation/complete"]


def test_consent_card_goes_through_link_request(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-link", MUSE_ROUTE)))
            await wait_for(lambda: elicit.requests)
            assert len(elicit.requests) == 1
            request = elicit.requests[0]
            assert request.url.startswith("http://127.0.0.1:8001/a/")
            assert TEXT["title"] in request.message
            assert request.message.endswith("Open the page to answer.")
            card = newest_card(built, "s-link")
            assert card is not None and card.action == "consent_hosted_model"
            assert card.state == "waits"
            assert request.url == f"http://127.0.0.1:8001/a/{card.page_token}"
            assert card.card_id not in request.message and card.digest not in request.message
            assert card.card_id not in request.url and card.digest not in request.url
            assert not task.done()
            cookies = await _sign_in_owner(engine, built.app)
            await _approve_on_page(built.app, cookies, card.page_token)
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted" and out["action"] == "consent_hosted_model", out
            assert out["text"] == TEXT["recorded"], out
            blob = json.dumps(out)
            assert "/a/" not in blob and card.page_token not in blob, out
            assert "link" not in out and "token" not in blob, out
            assert "card_id" not in blob and "digest" not in blob, out
            assert "4870" not in blob and "INV-" not in blob, out
            complete = await _completions(notes)
            assert complete[0].params.elicitation_id == request.elicitation_id

    asyncio.run(scenario())


def test_consent_card_fallback_without_url_requests(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-fallback", MUSE_ROUTE)))
        assert out["kind"] == "card_waits" and out["waits_for"] == "you", out
        assert out["action"] == "consent_hosted_model", out
        assert out["link"].startswith("http://127.0.0.1:8001/a/"), out
        card = newest_card(built, "s-fallback")
        assert card is not None and card.action == "consent_hosted_model"
        assert out["link"] == f"http://127.0.0.1:8001/a/{card.page_token}"

    asyncio.run(scenario())


def test_after_approval_same_route_reads_other_route_own_card(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-go", MUSE_ROUTE)))
            await wait_for(lambda: elicit.requests)
            first_url = elicit.requests[0].url
            cookies = await _sign_in_owner(engine, built.app)
            await _approve_on_page(built.app, cookies, _token_from_url(first_url))
            first = tool_payload(await asyncio.wait_for(task, 15))
            assert first["kind"] == "posted", first
            assert first["action"] == "consent_hosted_model", first
            reads = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-go", MUSE_ROUTE)))
            assert reads["kind"] == "read", reads
            assert reads["data"]["value"] == "4870.00", reads
            other_task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-go", ANTHROPIC_ROUTE)))
            await wait_for(lambda: len(elicit.requests) >= 2)
            second_url = elicit.requests[1].url
            assert second_url.startswith("http://127.0.0.1:8001/a/")
            assert second_url != first_url
            await _approve_on_page(built.app, cookies, _token_from_url(second_url))
            other = tool_payload(await asyncio.wait_for(other_task, 15))
            assert other["kind"] == "posted", other
            assert other["action"] == "consent_hosted_model", other
            reads_other = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-go", ANTHROPIC_ROUTE)))
            assert reads_other["kind"] == "read", reads_other

    asyncio.run(scenario())


def test_marked_books_need_no_consent(engine):
    assert door.books_marked(engine) is True

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=True)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-marked", MUSE_ROUTE)))
            assert out["kind"] == "read", out
            assert out["data"]["value"] == "4870.00", out
            assert elicit.requests == []
        assert [card for card in built.store._cards.values()
                if card.action == "consent_hosted_model"] == []

    asyncio.run(scenario())


def test_link_request_off_keeps_consent_fallback(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False, link_request="off")
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-off", MUSE_ROUTE)))
            assert out["kind"] == "card_waits" and out["waits_for"] == "you", out
            assert out["action"] == "consent_hosted_model", out
            assert out["link"].startswith("http://127.0.0.1:8001/a/"), out
            assert elicit.requests == []

    asyncio.run(scenario())


def test_consent_for_person_who_may_not_approve_sends_no_link_request(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(
            conn, "Mgr", ["view", "draft", "approve", "post"], [company])

    async def scenario():
        mgr = door.person(engine, "Mgr")
        built = build_open(engine, mgr, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-mgr", MUSE_ROUTE)))
            assert out == {"kind": "card_waits", "action": "consent_hosted_model",
                           "waits_for": "another person",
                           "text": "The card is ready. It waits for a person who may approve it."}
            assert elicit.requests == []

    asyncio.run(scenario())
