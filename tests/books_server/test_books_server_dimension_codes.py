"""Through the tool server: both tag actions with a code, answered yes on the page, then the list read."""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi_json, build_open, meta, newest_card, tool_payload,
                                       wait_for)


async def _call_and_approve(client, elicit, built, session, action, fields):
    seen = len(elicit.requests)
    task = asyncio.ensure_future(client.call_tool(action, fields, meta=meta(session)))
    await wait_for(lambda: len(elicit.requests) > seen)
    card = newest_card(built, session)
    assert card is not None and card.state == "waits"
    token = card.page_token
    status, payload = await asgi_json(built.app, "GET", f"/api/cards/{token}")
    assert status == 200 and payload["state"] == "waits", payload
    status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                       {"version": payload["version"]})
    assert status == 200 and answered["state"] == "posted", answered
    out = tool_payload(await asyncio.wait_for(task, 15))
    assert out["kind"] == "posted" and out["action"] == action, out
    return payload, answered, out


def test_tool_server_names_coded_tags_and_lists_them(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            shown, answered, out = await _call_and_approve(
                client, elicit, built, "s-dim-kind", "add_dimension_kind",
                {"name": "Department", "code": "DEPT"})
            assert [row["label"] for row in shown["rows"]] == ["Company", "Kind", "Code", "Next"]
            assert answered["text"] == "Named the tag kind Department (code DEPT)."
            assert answered["data"] == {"name": "Department", "code": "DEPT"}
            assert out["data"] == answered["data"]

            shown, answered, out = await _call_and_approve(
                client, elicit, built, "s-dim-value", "add_dimension_value",
                {"kind": "Department", "name": "Ops", "code": "D02"})
            assert [row["label"] for row in shown["rows"]] == ["Company", "Kind", "Value", "Code"]
            assert answered["text"] == "Named the Department tag Ops (code D02)."
            assert answered["data"] == {"kind": "Department", "name": "Ops", "code": "D02"}
            assert out["data"] == answered["data"]

            result = await client.call_tool("list_dimensions", {}, meta=meta("s-dim-list"))
            listed = tool_payload(result)
            assert listed["kind"] == "read" and listed["action"] == "list_dimensions", listed
            assert listed["text"] == "Tag kinds: 1.\n  DEPT Department: D02 Ops"
            assert listed["data"] == {"kinds": [
                {"name": "Department", "code": "DEPT",
                 "values": [{"name": "Ops", "code": "D02", "frozen": False}]}]}

    asyncio.run(scenario())
