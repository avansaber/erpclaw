"""Link fallback: a client that cannot show a
link gets card_waits with the link at once, and the outcome comes later
through get_approval_status."""
from __future__ import annotations

import asyncio
import json

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       latest_approval, meta, newest_card,
                                       pictures, tool_payload)


def test_client_without_link_gets_card_waits_then_status(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy") as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Link Customer"}, meta=meta("s-link"))
                out = tool_payload(result)
                assert out["kind"] == "card_waits" and out["waits_for"] == "you"
                assert out["link"].startswith("http://127.0.0.1:8001/a/")
                assert out["text"] == ("The card is ready. Open the link to answer. "
                                       "Then ask for the status.")
                card_id, digest = latest_approval(pic)
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob
                token = newest_card(built, "s-link").page_token
                assert out["link"] == f"http://127.0.0.1:8001/a/{token}"

                result = await client.call_tool("get_approval_status", {}, meta=meta("s-link"))
                status = tool_payload(result)
                assert status == {"kind": "card_status", "status": "waits", "waits_for": "you"}

                result = await client.call_tool("get_approval_status", {},
                                                meta=meta("s-link-other"))
                assert tool_payload(result) == {"kind": "card_status", "status": "none"}

                answer = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                         {"version": newest_card(built, "s-link").version})
                assert answer[0] == 200 and answer[1]["state"] == "posted"

                result = await client.call_tool("get_approval_status", {}, meta=meta("s-link"))
                status = tool_payload(result)
                assert status["kind"] == "card_status" and status["status"] == "answered"
                assert status["outcome"]["kind"] == "posted"
                assert status["outcome"]["action"] == "add_customer"
                blob = json.dumps(status)
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob

    asyncio.run(scenario())


def test_link_request_off_behaves_like_no_link(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, link_request="off")
        elicit = Elicitation("accept")
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Off Customer"}, meta=meta("s-off"))
                out = tool_payload(result)
                assert out["kind"] == "card_waits" and out["waits_for"] == "you"
                assert out["link"].startswith("http://127.0.0.1:8001/a/")
                assert elicit.requests == []
                card_id, digest = latest_approval(pic)
                assert card_id not in json.dumps(out) and digest not in json.dumps(out)
                token = newest_card(built, "s-off").page_token
                answer = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                         {"version": newest_card(built, "s-off").version})
                assert answer[1]["state"] == "posted"
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-off"))
                status = tool_payload(result)
                assert status["status"] == "answered"
                assert status["outcome"]["kind"] == "posted"

    asyncio.run(scenario())
