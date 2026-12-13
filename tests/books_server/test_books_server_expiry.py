"""Too old: a card nobody answers in time ends
as too old, and the page calls the door no more for it."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from mcp import Client

from erpclaw_core import approvals, door
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       changed, latest_approval, meta,
                                       newest_card, picture, pictures,
                                       tool_payload, wait_for)


def test_too_old_card_answers_nothing_and_posts_nothing(engine, monkeypatch):
    # the card's own life is short: the server counts down from the card's expiry
    monkeypatch.setattr(approvals, "VALID_FOR", timedelta(seconds=1))

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, valid_for=timedelta(seconds=1))
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Old Customer"}, meta=meta("s-old"))
                out = tool_payload(result)
                assert out == {"kind": "too_old", "action": "add_customer",
                               "text": "The card was not answered in time. Nothing was saved."}
                card_id, digest = latest_approval(pic)
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob
                token = newest_card(built, "s-old").page_token
                settled = picture(pic)
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": newest_card(built, "s-old").version})
                assert status == 200 and answered["state"] == "too_old"
                assert picture(pic) == settled
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-old"))
                status = tool_payload(result)
                assert status["status"] == "answered"
                assert status["outcome"]["kind"] == "too_old"
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())
