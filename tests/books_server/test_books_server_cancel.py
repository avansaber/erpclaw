"""Cancelled call: cancelling while the call
waits stops the card and posts nothing; cancelling after yes keeps posted."""
from __future__ import annotations

import asyncio
import contextlib
import json

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, approval_status, asgi_json,
                                       build_open, changed, latest_approval,
                                       meta, newest_card, picture, pictures,
                                       tool_payload, wait_for)


def test_cancel_while_waiting_stops_card(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Stopped Customer"}, meta=meta("s-stop")))
                await wait_for(lambda: elicit.requests)
                card_id, digest = latest_approval(pic)
                token = newest_card(built, "s-stop").page_token
                await asyncio.sleep(0.2)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                await wait_for(lambda: newest_card(built, "s-stop").state != "waits")
                assert newest_card(built, "s-stop").state == "stopped"
                await wait_for(lambda: approval_status(pic, card_id) == "declined")
                settled = picture(pic)
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": newest_card(built, "s-stop").version})
                assert status == 200 and answered["state"] == "stopped"
                assert "card_id" not in answered and "digest" not in answered
                assert picture(pic) == settled
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-stop"))
                blob = json.dumps(tool_payload(result))
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())


def test_cancel_after_yes_keeps_posted(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Kept Customer"}, meta=meta("s-kept")))
                await wait_for(lambda: elicit.requests)
                token = newest_card(built, "s-kept").page_token
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": newest_card(built, "s-kept").version})
                assert status == 200 and answered["state"] == "posted"
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    result = await task
                    assert tool_payload(result)["kind"] == "posted"
                assert newest_card(built, "s-kept").state == "posted"
                status, shown = await asgi_json(built.app, "GET", f"/api/cards/{token}")
                assert shown["state"] == "posted"
            after = picture(pic)
        assert "party" in changed(before, after)

    asyncio.run(scenario())
