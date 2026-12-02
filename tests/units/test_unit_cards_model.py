"""The two unit cards from a stand-in model's tool calls.

The stand-in model service gets the tool list the books server offers, as a
chat program sends it, and answers with a scripted call of each unit tool.
The test plays each call on the books server as the chat program does (the
`books_` prefix off, the arguments as the model wrote them): the server
answers `card_waits`, and the approved card changes the item.
"""
from __future__ import annotations

import asyncio
import json
import urllib.request

import pytest
from sqlalchemy import select

import chatside.mock_model as mock_model
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

PREFIX = "books_"
SCRIPT = [
    {"call": {"name": "books_add_unit",
              "arguments": {"name": "box", "category": "each", "factor": "1000"}}},
    {"call": {"name": "books_set_item_units",
              "arguments": {"item": "Nails", "purchase_unit": "box"}}},
]


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Unit Model Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        made = door.act(eng, "add_item", {"name": "Nails", "price": "0.10", "unit": "each"}, owner)
        assert made["kind"] == "card", made
        assert door.approve(eng, made["card_id"], made["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _model_call(base_url: str, tools: list[dict]) -> tuple[str, dict]:
    """One request to the stand-in model with the offered tools; its tool call."""
    payload = json.dumps({"model": "mock-small", "stream": True, "tools": tools,
                          "messages": [{"role": "user", "content": "units"}]}).encode()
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


def test_stand_in_model_calls_make_both_unit_cards(books):
    from mcp import Client

    from erpclaw_books_server.app import build_app
    from erpclaw_books_server.settings import Settings

    eng, owner = books
    server, base_url = mock_model.start(SCRIPT)
    texts = []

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
                                                meta={"ai.opencode/sessionID": f"units-model-{turn}"})
                assert result.is_error is False
                out = json.loads(result.content[0].text)
                assert out["kind"] == "card_waits" and out["action"] == name[len(PREFIX):], out
                card_id, digest = _latest_approval(eng)
                posted = door.approve(eng, card_id, digest, owner)
                assert posted["kind"] == "posted", posted
                texts.append(posted["text"])

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
    offered = {tool["function"]["name"]: tool["function"] for tool in server.requests[0]["tools"]}
    assert offered["books_add_unit"]["parameters"]["properties"]["factor"]["type"] == "string"
    assert offered["books_set_item_units"]["parameters"]["required"] == ["item"]
    assert texts == ["Added the unit box: 1 box = 1000 each.", "Set the units of Nails."]
    with eng.connect() as conn:
        nails = conn.execute(select(m.item).where(m.item.c.name == "Nails")).mappings().one()
        boxes = conn.execute(select(m.uom.c.factor).where(m.uom.c.name == "box")).scalars().all()
    assert (nails["unit"], nails["purchase_unit"], nails["sales_unit"]) == ("each", "box", None)
    assert boxes == ["1000"]
