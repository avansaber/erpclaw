"""Both tools through the tool server and a stand-in model, and the list the chat way sees."""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from pathlib import Path

from mcp import Client
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "books_server"))

from chatside import mock_model  # noqa: E402
from test_books_server_helpers import build_open, meta, tool_payload  # noqa: E402

from catalog_setup import owner, play, read, receive, stock_item  # noqa: E402


def test_chat_way_sees_both_tools(engine):
    who = owner(engine)
    names = {t["function"]["name"] for t in door.tools(engine, who)}
    assert "set_item_category" in names
    assert "list_catalog" in names
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in door.tools(engine, who)}
    assert set(schemas["set_item_category"]["properties"]) == {"item", "category"}
    assert set(schemas["list_catalog"]["properties"]) == {"category", "query", "page"}


def test_catalog_read_over_mcp(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    receive(engine, who, monkeypatch, "Bolt M8x30", "200", rate="0.25")

    async def scenario():
        built = build_open(engine, who)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("list_catalog", {"category": "Fasteners"},
                                            meta=meta("s-catalog"))
        return tool_payload(result)

    payload = asyncio.run(scenario())
    assert payload["kind"] == "read" and payload["action"] == "list_catalog"
    assert payload["data"] == {"count": 1, "page": 1}
    assert {(a["what"], a["of"]): a["value"] for a in payload["amounts"]} == {
        ("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}


def test_put_item_in_category_over_mcp(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")

    async def scenario():
        built = build_open(engine, who)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "set_item_category", {"item": "Bolt M8x30", "category": "Fasteners / Metric"},
                meta=meta("s-catalog-put"))
        return tool_payload(result)

    payload = asyncio.run(scenario())
    assert payload["kind"] == "card_waits", payload
    assert payload["action"] == "set_item_category"
    assert payload["waits_for"] == "you"
    assert payload["link"].startswith("http://127.0.0.1:8001/a/"), payload
    with engine.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).where(
            m.approval.c.contract == "set_item_category", m.approval.c.status == "pending"
        ).order_by(m.approval.c.created_at.desc())).first()
    posted = door.approve(engine, row.id, row.digest, who)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"item": "Bolt M8x30", "category": "Fasteners / Metric"}


def _post_model(base_url, body):
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req) as resp:
        assert resp.headers.get_content_type() == "text/event-stream"
        return resp.read().decode("utf-8")


def _model_calls(base_url, turns):
    """The tool calls the stand-in model makes, in order, as (name, arguments)."""
    calls = []
    for _ in range(turns):
        body = {"model": "mock-small", "messages": [{"role": "user", "content": "go"}], "stream": True}
        events = [e for e in _post_model(base_url, body).split("\n\n") if e.strip()]
        first = json.loads(events[0].split("data:", 1)[1].strip())
        for call in first["choices"][0]["delta"]["tool_calls"]:
            calls.append((call["function"]["name"], json.loads(call["function"]["arguments"])))
    return calls


def test_stand_in_model_calls_play_through_the_door(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    script = [
        {"call": {"name": "set_item_category",
                  "arguments": {"item": "Bolt M8x30", "category": "Fasteners / Metric"}}},
        {"call": {"name": "list_catalog", "arguments": {"category": "Fasteners"}}},
        {"text": "done"},
    ]
    server, base = mock_model.start(script)
    try:
        calls = _model_calls(base, 2)
    finally:
        server.shutdown()
        server.server_close()
    assert [name for name, _args in calls] == ["set_item_category", "list_catalog"]
    for name, args in calls:
        REGISTRY.contracts[name].input_model.model_validate(args)
    _card, posted = play(engine, who, calls[0][0], calls[0][1], monkeypatch)
    assert posted["data"] == {"item": "Bolt M8x30", "category": "Fasteners / Metric"}
    out = read(engine, who, calls[1][0], calls[1][1], monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
