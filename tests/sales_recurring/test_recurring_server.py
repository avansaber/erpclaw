"""The new actions through the tool server and the chat way.

The door is the same path the tool server calls; here one read goes over
MCP, and the chat way sees the new tools with their model texts.
"""
from __future__ import annotations

import asyncio

import importlib.util
from pathlib import Path

from mcp import Client

from erpclaw_core import door
from test_recurring_make import _owner, _play

_HELPERS = Path(__file__).resolve().parents[1] / "books_server" / "test_books_server_helpers.py"
_spec = importlib.util.spec_from_file_location("bs_helpers", _HELPERS)
_bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bs)
build_open, meta, tool_payload = _bs.build_open, _bs.meta, _bs.tool_payload


def test_due_read_over_mcp(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-11-15")

    async def scenario():
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("list_due_invoices", {"date": "2026-11-15"},
                                            meta=meta("s-due"))
        return tool_payload(result)

    payload = asyncio.run(scenario())
    assert payload["kind"] == "read" and payload["action"] == "list_due_invoices"
    assert payload["data"]["count"] == 2


def test_chat_way_sees_recurring_tools(engine):
    owner = _owner(engine)
    names = {t["function"]["name"] for t in door.tools(engine, owner)}
    for action in ("create_recurring_invoice", "change_recurring_invoice", "pause_recurring_invoice",
                   "resume_recurring_invoice", "end_recurring_invoice", "skip_recurring_run",
                   "list_recurring_invoices", "list_due_invoices", "make_due_invoices"):
        assert action in names, action
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in door.tools(engine, owner)}
    # A field the owner did not say is left out
    assert "Leave out" in schemas["create_recurring_invoice"]["properties"]["items"]["description"] or \
        "Leave out" in str(schemas["create_recurring_invoice"])
