"""A repeated tools/call returns the first result and makes no second card.

When the chat program sends the same tools/call twice
(a retry after a timeout), the second call waits on the conversation lock
while the first card waits, then makes a second card for the same request.
Approving both posts a double document.

The fix: the books server keeps the call id of each tools/call for the
conversation (the JSON-RPC request id, with the person, the conversation,
the connection, the tool name and the fields), and a repeated call returns
the first result and makes no new card. A new id behaves as today, and so
does the same id on another connection or with other fields.
"""
from __future__ import annotations

import asyncio
import json

from mcp import Client
from mcp.types import CallToolResult

from erpclaw_core import door
from test_books_server_helpers import (INVOICE, Elicitation, asgi_json,
                                       build_open, newest_card, tool_payload,
                                       wait_for)


async def _raw_call(client: Client, name: str, arguments: dict,
                    session_id: str, request_id: str) -> dict:
    """One tools/call under an explicit JSON-RPC request id.

    ``Client.call_tool`` mints a fresh id per call, so a retry with the same
    id goes through the dispatcher's ``request_id`` option directly. The
    server-to-client elicitation still flows through the session's
    ``elicitation_callback`` on the same dispatcher.
    """
    params = {"name": name, "arguments": arguments,
              "_meta": {"ai.opencode/sessionID": session_id}}
    raw = await client.session._dispatcher.send_raw_request(
        "tools/call", params, {"request_id": request_id})
    result = CallToolResult.model_validate(raw)
    return tool_payload(result)


def test_repeated_call_id_returns_first_result_and_makes_no_second_card(engine):
    """On one connection a call id is in flight once (the client refuses a
    second), so the repeat comes after the first call ended."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit1 = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit1) as client1:
            first = asyncio.ensure_future(_raw_call(
                client1, "create_invoice", dict(INVOICE),
                "s-repeat", "repeat-1"))
            try:
                await wait_for(lambda: elicit1.requests)
                assert len(built.store._cards) == 1 and len(elicit1.requests) == 1
                card = newest_card(built, "s-repeat")
                assert card is not None
                status, answered = await asgi_json(
                    built.app, "POST", f"/api/cards/{card.page_token}/yes",
                    {"version": card.version})
                assert status == 200 and answered["state"] == "posted"

                out1 = await asyncio.wait_for(first, 15)
                assert out1["kind"] == "posted"
                assert out1["action"] == "create_invoice"
                number = out1["data"]["number"]

                out2 = await asyncio.wait_for(_raw_call(
                    client1, "create_invoice", dict(INVOICE),
                    "s-repeat", "repeat-1"), 15)
                assert len(elicit1.requests) == 1, (
                    "the repeated call asked for a second link: "
                    "it made a second card")
                assert len(built.store._cards) == 1, (
                    "the repeated call made a second card")
                assert out2["kind"] == "posted"
                assert out2["data"]["number"] == number
                assert out2 == out1
                assert "http://127.0.0.1:8001/a/" not in json.dumps(out2)
            finally:
                if not first.done():
                    first.cancel()
                    try:
                        await first
                    except BaseException:
                        pass

    asyncio.run(scenario())


def test_the_same_call_id_on_another_connection_is_a_new_call(engine):
    """A program that connects again counts its call ids from the start, so
    the same id on another connection is a new call with its own card."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit1, elicit2 = Elicitation("accept"), Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit1) as client1:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit2) as client2:
                first = asyncio.ensure_future(_raw_call(
                    client1, "create_invoice", dict(INVOICE),
                    "s-repeat", "repeat-1"))
                try:
                    await wait_for(lambda: elicit1.requests)
                    second = asyncio.ensure_future(_raw_call(
                        client2, "create_invoice", dict(INVOICE),
                        "s-repeat", "repeat-1"))
                    try:
                        await asyncio.sleep(0.5)
                        assert not first.done() and not second.done()
                        card = newest_card(built, "s-repeat")
                        status, answered = await asgi_json(
                            built.app, "POST", f"/api/cards/{card.page_token}/yes",
                            {"version": card.version})
                        assert status == 200 and answered["state"] == "posted"
                        out1 = await asyncio.wait_for(first, 15)
                        assert out1["kind"] == "posted"
                        await wait_for(lambda: len(elicit2.requests) == 1)
                        assert len(built.store._cards) == 2
                        assert not second.done()
                    finally:
                        if not second.done():
                            second.cancel()
                            try:
                                await second
                            except BaseException:
                                pass
                finally:
                    if not first.done():
                        first.cancel()
                        try:
                            await first
                        except BaseException:
                            pass

    asyncio.run(scenario())


def test_new_call_id_makes_new_card_as_today(engine):
    """A call with a new id still makes its own card after the first posts."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit1, elicit2 = Elicitation("accept"), Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit1) as client1:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit2) as client2:
                first = asyncio.ensure_future(_raw_call(
                    client1, "create_invoice", dict(INVOICE),
                    "s-new", "new-1"))
                try:
                    await wait_for(lambda: elicit1.requests)
                    second = asyncio.ensure_future(_raw_call(
                        client2, "create_invoice", dict(INVOICE),
                        "s-new", "new-2"))
                    try:
                        await asyncio.sleep(0.5)
                        assert not first.done() and not second.done()

                        card = newest_card(built, "s-new")
                        status, answered = await asgi_json(
                            built.app, "POST", f"/api/cards/{card.page_token}/yes",
                            {"version": card.version})
                        assert status == 200 and answered["state"] == "posted"
                        out1 = await asyncio.wait_for(first, 15)
                        assert out1["kind"] == "posted"

                        await wait_for(lambda: len(elicit2.requests) == 1)
                        assert len(built.store._cards) == 2
                        assert not second.done()
                    finally:
                        if not second.done():
                            second.cancel()
                            try:
                                await second
                            except BaseException:
                                pass
                finally:
                    if not first.done():
                        first.cancel()
                        try:
                            await first
                        except BaseException:
                            pass

    asyncio.run(scenario())


def test_repeated_call_id_without_link_request_returns_same_card_then_outcome(engine):
    """Without a link request the call returns at once; a repeat returns the
    same card while it waits and its outcome once answered, with no new card."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, link_request="off")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=Elicitation("accept")) as client:
            out1 = await _raw_call(client, "create_invoice", dict(INVOICE),
                                   "s-off", "off-1")
            assert out1["kind"] == "card_waits" and out1["waits_for"] == "you"
            assert out1["link"].startswith("http://127.0.0.1:8001/a/")
            assert len(built.store._cards) == 1

            out2 = await _raw_call(client, "create_invoice", dict(INVOICE),
                                   "s-off", "off-1")
            assert out2 == out1, "the repeated call id made a second card"
            assert len(built.store._cards) == 1

            card = newest_card(built, "s-off")
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"

            out3 = await _raw_call(client, "create_invoice", dict(INVOICE),
                                   "s-off", "off-1")
            assert out3["kind"] == "posted"
            assert out3["data"]["number"] == answered["data"]["number"]
            assert len(built.store._cards) == 1

    asyncio.run(scenario())
