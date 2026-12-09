"""The two barcode cards from a stand-in model's tool calls.

The stand-in model service gets the tool list the books server offers, as a
chat program sends it, and answers with a scripted call of each barcode tool.
The test plays each call on the books server as the chat program does (the
`books_` prefix off, the arguments as the model wrote them): the server
answers `card_waits`, and the approved card adds the barcode, then removes it.
"""
from __future__ import annotations

import asyncio
import json
import urllib.request

import pytest
from sqlalchemy import select

import chatside.mock_model as mock_model
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_stock import barcodes

PREFIX = "books_"
CODE = "5901234123457"
SCRIPT = [
    {"call": {"name": "books_add_barcode", "arguments": {"code": CODE, "item": "Widget"}}},
    {"call": {"name": "books_remove_barcode", "arguments": {"code": CODE}}},
]


@pytest.fixture
def books(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_item", {"name": "Widget", "price": "12.00", "unit": "each",
                                         "kind": "stock", "valuation_method": "fifo"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    yield engine, owner


def _model_call(base_url: str, tools: list[dict]) -> tuple[str, dict]:
    """One request to the stand-in model with the offered tools; its tool call."""
    payload = json.dumps({"model": "mock-small", "stream": True, "tools": tools,
                          "messages": [{"role": "user", "content": "barcodes"}]}).encode()
    request = urllib.request.Request(base_url + "/v1/chat/completions", data=payload,
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
    for line in body.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        for choice in json.loads(line[len("data: "):]).get("choices", []):
            for call in choice.get("delta", {}).get("tool_calls") or []:
                return call["function"]["name"], json.loads(call["function"]["arguments"])
    raise AssertionError(f"the stand-in model made no call: {body}")


def _latest_approval(eng):
    with eng.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).order_by(
            m.approval.c.created_at.desc(), m.approval.c.id.desc())).first()
    return row[0], row[1]


def test_stand_in_model_calls_add_and_remove_a_barcode(books):
    from erpclaw_books_server.app import build_app
    from erpclaw_books_server.settings import Settings
    from mcp import Client

    eng, owner = books
    server, base_url = mock_model.start(SCRIPT)
    texts, present = [], []

    async def scenario():
        settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                            public_url="http://127.0.0.1:8001", tools=None,
                            link_request="auto", open_page=True, open_token="5" * 43)
        built = build_app(eng, settings=settings, person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
            tools = [{"type": "function", "function": {"name": PREFIX + tool.name,
                                                       "description": tool.description,
                                                       "parameters": tool.input_schema}}
                     for tool in listed.tools]
            for turn in range(len(SCRIPT)):
                name, arguments = await asyncio.to_thread(_model_call, base_url, tools)
                assert name.startswith(PREFIX), name
                result = await client.call_tool(name[len(PREFIX):], arguments,
                                                meta={"ai.opencode/sessionID": f"barcode-model-{turn}"})
                assert result.is_error is False
                out = json.loads(result.content[0].text)
                assert out["kind"] == "card_waits" and out["action"] == name[len(PREFIX):], out
                card_id, digest = _latest_approval(eng)
                posted = door.approve(eng, card_id, digest, owner)
                assert posted["kind"] == "posted", posted
                texts.append(posted["text"])
                with eng.connect() as conn:
                    present.append(conn.execute(select(barcodes.barcode.c.code).where(
                        barcodes.barcode.c.code == CODE)).scalar_one_or_none())

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
    offered = {tool["function"]["name"]: tool["function"] for tool in server.requests[0]["tools"]}
    add = offered["books_add_barcode"]["parameters"]
    assert add["properties"]["code"]["type"] == "string"
    # The code is the one field every add needs: it names an item, or a bin with its warehouse.
    assert add["required"] == ["code"]
    assert {"item", "bin", "warehouse", "unit", "type"} <= set(add["properties"])
    assert offered["books_remove_barcode"]["parameters"]["required"] == ["code"]
    assert texts == [f"Added barcode {CODE} to Widget.", f"Removed barcode {CODE} from Widget."]
    assert present == [CODE, None]
