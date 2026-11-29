"""Change something" on the page passes its note to the decline of the door.

Through the tool server and the page: a card, "Change something" with a note,
then the next card of the same conversation says `replaces` true; one more
card says false. A plain "No" passes no note, so the next card says false.
"""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       meta, newest_card, tool_payload,
                                       wait_for)


INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
INVOICE_THREE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "3"}]}


def test_change_note_sets_replaces_once_then_false(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            first = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-change-note")))
            await wait_for(lambda: elicit.requests)
            token1 = newest_card(built, "s-change-note").page_token
            note = "actually make it 3"
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{token1}/change", {"note": note})
            assert status == 200 and answered["state"] == "change_asked"
            assert answered["note"] == note
            out1 = tool_payload(await asyncio.wait_for(first, 15))
            assert out1["kind"] == "change_asked" and out1["note"] == note

            second = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_THREE), meta=meta("s-change-note")))
            await wait_for(lambda: len(elicit.requests) == 2)
            card2 = newest_card(built, "s-change-note")
            assert card2.page_token != token1
            assert card2.card["replaces"] is True
            status, shown2 = await asgi_json(built.app, "GET", f"/api/cards/{card2.page_token}")
            assert status == 200 and shown2["replaces"] is True
            status, answered2 = await asgi_json(
                built.app, "POST", f"/api/cards/{card2.page_token}/no")
            assert status == 200 and answered2["state"] == "declined"
            out2 = tool_payload(await asyncio.wait_for(second, 15))
            assert out2["kind"] == "declined"

            third = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_THREE), meta=meta("s-change-note")))
            await wait_for(lambda: len(elicit.requests) == 3)
            card3 = newest_card(built, "s-change-note")
            assert card3.page_token != card2.page_token
            assert card3.card["replaces"] is False
            status, shown3 = await asgi_json(built.app, "GET", f"/api/cards/{card3.page_token}")
            assert status == 200 and shown3["replaces"] is False
            status, _ = await asgi_json(
                built.app, "POST", f"/api/cards/{card3.page_token}/no")
            assert status == 200
            out3 = tool_payload(await asyncio.wait_for(third, 15))
            assert out3["kind"] == "declined"

    asyncio.run(scenario())


def test_plain_no_sets_no_replaces(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            first = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-plain-no")))
            await wait_for(lambda: elicit.requests)
            token1 = newest_card(built, "s-plain-no").page_token
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{token1}/no")
            assert status == 200 and answered["state"] == "declined"
            out1 = tool_payload(await asyncio.wait_for(first, 15))
            assert out1["kind"] == "declined"

            second = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_THREE), meta=meta("s-plain-no")))
            await wait_for(lambda: len(elicit.requests) == 2)
            card2 = newest_card(built, "s-plain-no")
            assert card2.page_token != token1
            assert card2.card["replaces"] is False
            status, shown2 = await asgi_json(built.app, "GET", f"/api/cards/{card2.page_token}")
            assert status == 200 and shown2["replaces"] is False
            status, _ = await asgi_json(
                built.app, "POST", f"/api/cards/{card2.page_token}/no")
            assert status == 200
            out2 = tool_payload(await asyncio.wait_for(second, 15))
            assert out2["kind"] == "declined"

    asyncio.run(scenario())
