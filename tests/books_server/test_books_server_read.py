"""A read tool returns the door's read result."""
from __future__ import annotations

import asyncio
import json

from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import build_open, meta, pictures, tool_payload


def test_read_tool_returns_door_result(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("get_metric", {"metric": "receivables"},
                                            meta=meta("s-read"))
        payload = tool_payload(result)
        with pictures() as pic:
            expected = door.act(pic, "get_metric", {"metric": "receivables"}, owner)
        assert payload == expected
        assert payload["kind"] == "read" and payload["action"] == "get_metric"

    asyncio.run(scenario())


def test_read_refusal_passes_through_unchanged(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("get_metric", {"metric": 123},
                                            meta=meta("s-read-bad"))
        payload = tool_payload(result)
        with pictures() as pic:
            expected = door.act(pic, "get_metric", {"metric": 123}, owner)
        assert payload == expected
        assert payload["kind"] == "refusal"

    asyncio.run(scenario())


def test_unknown_action_returns_nothing_fits(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("run_payroll", {}, meta=meta("s-read-unknown"))
        payload = tool_payload(result)
        assert payload["kind"] == "nothing_fits" and payload["action"] == "run_payroll"

    asyncio.run(scenario())
