"""Declined change, change asked: no on the
page declines and saves nothing; change something keeps the note."""
from __future__ import annotations

import asyncio
import json

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi, asgi_json,
                                       build_open, changed,
                                       latest_approval, meta, newest_card,
                                       picture, pictures, tool_payload,
                                       wait_for)


def test_declined_change_saves_nothing(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Declined Customer"}, meta=meta("s-decline")))
                await wait_for(lambda: elicit.requests)
                card_id, digest = latest_approval(pic)
                token = newest_card(built, "s-decline").page_token
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/no")
                assert status == 200 and answered["state"] == "declined"
                assert "card_id" not in answered and "digest" not in answered
                result = await asyncio.wait_for(task, 15)
                out = tool_payload(result)
                assert out == {"kind": "declined", "action": "add_customer",
                               "text": "Not saved. Nothing changed in your books."}
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob
                status, page = await asgi(built.app, "GET", f"/a/{token}")
                assert "You said no. Nothing was saved." in page.decode()
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())


def test_change_asked_keeps_note_and_saves_nothing(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Changed Customer"}, meta=meta("s-change")))
                await wait_for(lambda: elicit.requests)
                card_id, digest = latest_approval(pic)
                token = newest_card(built, "s-change").page_token
                note = "make it 3, all three warehouses"
                status, answered = await asgi_json(
                    built.app, "POST", f"/api/cards/{token}/change", {"note": note})
                assert status == 200 and answered["state"] == "change_asked"
                assert answered["note"] == note
                assert "card_id" not in answered and "digest" not in answered
                result = await asyncio.wait_for(task, 15)
                out = tool_payload(result)
                assert out["kind"] == "change_asked" and out["action"] == "add_customer"
                assert out["note"] == note
                assert out["text"] == ("The person asked for a change. Nothing was saved. "
                                       "Prepare a new card that follows the note.")
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob
                status, page = await asgi(built.app, "GET", f"/a/{token}")
                shown = page.decode()
                assert "You asked for a change. Nothing was saved." in shown
                assert note in shown
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())
