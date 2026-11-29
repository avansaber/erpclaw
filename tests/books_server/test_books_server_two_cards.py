"""Two change calls of one conversation arrive at the
same time; the second waits its turn and sees the books after the first."""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       changed, meta, newest_card, picture,
                                       pictures, tool_payload, wait_for)


def test_two_changes_of_one_conversation_run_one_after_the_other(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                first = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Second Customer"}, meta=meta("s-two")))
                await wait_for(lambda: elicit.requests)
                second = asyncio.ensure_future(client.call_tool(
                    "create_invoice", {"customer": "Second Customer", "items": [
                        {"item": "Copper Wire", "quantity": "2"}]}, meta=meta("s-two")))
                await asyncio.sleep(0.5)
                assert not first.done() and not second.done()
                assert len(elicit.requests) == 1
                token1 = newest_card(built, "s-two").page_token
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token1}/yes",
                                                   {"version": newest_card(built, "s-two").version})
                assert status == 200 and answered["state"] == "posted"
                out1 = tool_payload(await asyncio.wait_for(first, 15))
                assert out1["kind"] == "posted" and out1["action"] == "add_customer"
                await wait_for(lambda: len(elicit.requests) == 2)
                assert elicit.requests[1].url.startswith("http://127.0.0.1:8001/a/")
                card2 = newest_card(built, "s-two")
                assert card2.page_token != token1
                assert card2.card["replaces"] is False
                status, answered = await asgi_json(
                    built.app, "POST", f"/api/cards/{card2.page_token}/yes",
                    {"version": card2.version})
                assert status == 200 and answered["state"] == "posted"
                out2 = tool_payload(await asyncio.wait_for(second, 15))
                assert out2["kind"] == "posted" and out2["action"] == "create_invoice"
                assert "Second Customer" in out2["text"]
            after = picture(pic)
        diff = changed(before, after)
        assert "party" in diff and "ledger_entry" in diff

    asyncio.run(scenario())


def test_cancelling_a_queued_call_leaves_the_first_alone(engine):
    async def scenario():
        import contextlib

        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            first = asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Queued First"}, meta=meta("s-queue")))
            await wait_for(lambda: elicit.requests)
            second = asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Queued Second"}, meta=meta("s-queue")))
            await asyncio.sleep(0.5)
            assert not first.done() and not second.done()
            second.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await second
            assert len(elicit.requests) == 1
            token = newest_card(built, "s-queue").page_token
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                               {"version": newest_card(built, "s-queue").version})
            assert status == 200 and answered["state"] == "posted"
            out = tool_payload(await asyncio.wait_for(first, 15))
            assert out["kind"] == "posted"

    asyncio.run(scenario())
