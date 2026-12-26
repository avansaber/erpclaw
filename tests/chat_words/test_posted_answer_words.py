"""The posted answer says who approved the card and carries the warnings that the card showed. A post within the
owner's limit says that no card was shown."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from mcp import Client
from mcp.types import CallToolResult

from erpclaw_core import door

sys.path.insert(0, str(Path(__file__).parent.parent / "books_server"))
from test_books_server_helpers import (INVOICE, Elicitation, asgi_json, build_open,  # noqa: E402
                                       meta, newest_card, tool_payload, wait_for)


async def _one(built, client, elicit, session: str) -> tuple[dict, dict]:
    task = asyncio.ensure_future(client.call_tool("create_invoice", dict(INVOICE), meta=meta(session)))
    await wait_for(lambda: len(elicit.requests) >= 1)
    card = newest_card(built, session)
    shown = list(card.card.get("warnings") or [])
    status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                       {"version": card.version})
    assert status == 200 and answered["state"] == "posted"
    result = await asyncio.wait_for(task, 15)
    assert isinstance(result, CallToolResult)
    return tool_payload(result), {"warnings": shown}


def test_a_posted_answer_names_who_approved_and_carries_the_warnings_of_the_card(engine):
    async def scenario():
        built = build_open(engine, door.person(engine))
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            first, _ = await _one(built, client, elicit, "s-words")
            elicit.requests.clear()
            second, card = await _one(built, client, elicit, "s-words")
        for out in (first, second):
            assert out["kind"] == "posted" and out["approved_by"]
            assert out["text"].endswith(f"{out['approved_by']} approved the card.")
        assert card["warnings"], "the second invoice for the same goods in a few minutes must warn"
        assert second["warnings"] == card["warnings"]

    asyncio.run(scenario())
