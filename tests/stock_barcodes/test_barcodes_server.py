"""The barcode cards where a model meets them: the books server tool call.

A model lists the offered tools, then calls one. The call waits for a person;
nothing posts until then. Widget is made a stock item through the door on the
demo books.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import Client

from erpclaw_core import door

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
from test_books_server_helpers import build_open, meta, newest_card, tool_payload  # noqa: E402


@pytest.fixture
def served(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_item", {"name": "Widget", "price": "12.00", "unit": "each",
                                         "kind": "stock", "valuation_method": "fifo"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    yield engine, owner


def test_model_lists_both_tools_with_text_schemas(served):
    async def scenario():
        eng, owner = served
        built = build_open(eng, owner, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        by_name = {tool.name: tool.input_schema for tool in listed.tools}
        assert "add_barcode" in by_name and "remove_barcode" in by_name
        for name in ("add_barcode", "remove_barcode"):
            schema = by_name[name]
            assert schema["properties"]["code"]["type"] == "string"
            assert "number" not in json.dumps(schema)

    asyncio.run(scenario())


def test_add_barcode_tool_call_waits_for_person(served):
    async def scenario():
        eng, owner = served
        built = build_open(eng, owner, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "add_barcode",
                {"code": "5901234123457", "type": "EAN-13", "item": "Widget"},
                meta=meta("s-barcodes"))
        out = tool_payload(result)
        assert out["kind"] == "card_waits", out
        card = newest_card(built, "s-barcodes")
        assert card is not None and card.action == "add_barcode"
        assert card.card["fields"]["code"] == "5901234123457"

    asyncio.run(scenario())


def test_remove_barcode_tool_call_waits_for_person(served):
    async def scenario():
        eng, owner = served
        first = door.act(eng, "add_barcode",
                         {"code": "5901234123457", "type": "EAN-13", "item": "Widget"}, owner)
        assert first["kind"] == "card", first
        assert door.approve(eng, first["card_id"], first["digest"], owner)["kind"] == "posted"
        built = build_open(eng, owner, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("remove_barcode", {"code": "5901234123457"},
                                            meta=meta("s-barcodes-remove"))
        out = tool_payload(result)
        assert out["kind"] == "card_waits", out
        card = newest_card(built, "s-barcodes-remove")
        assert card is not None and card.action == "remove_barcode"

    asyncio.run(scenario())
