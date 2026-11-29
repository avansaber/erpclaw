"""The new actions through the tool server and the chat way.

The door is the same path the tool server calls; here one read goes over
MCP, and the chat way sees the new tools with their model texts.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

from sqlalchemy import select

from mcp import Client

from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from file_samples import PDF

_HELPERS = Path(__file__).resolve().parents[1] / "books_server" / "test_books_server_helpers.py"
_spec = importlib.util.spec_from_file_location("bs_helpers", _HELPERS)
_bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bs)
build_open, meta, tool_payload = _bs.build_open, _bs.meta, _bs.tool_payload


def _owner(eng):
    return door.person(eng)


def _invoice_number(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.status == "submitted").order_by(t.invoice.c.number).limit(1)).scalar_one()


def test_list_read_over_mcp(engine):
    owner = _owner(engine)
    number = _invoice_number(engine)
    with engine.begin() as conn:
        core_uploads.hold(company_ctx(conn), "owner", "contract.pdf", PDF)
    card = door.act(engine, "attach_files", {"document": number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted

    async def scenario():
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("list_attachments", {"document": number},
                                            meta=meta("s-list"))
        return tool_payload(result)

    payload = asyncio.run(scenario())
    assert payload["kind"] == "read" and payload["action"] == "list_attachments"
    assert payload["data"]["count"] == 1
    assert payload["data"]["files"][0]["name"] == "contract.pdf"


def test_chat_way_sees_attachment_tools(engine):
    owner = _owner(engine)
    names = {t["function"]["name"] for t in door.tools(engine, owner)}
    for action in ("attach_files", "remove_attachment", "list_attachments", "email_estimate"):
        assert action in names, action
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in door.tools(engine, owner)}
    # A field the owner did not say is left out
    assert "Leave out" in schemas["attach_files"]["properties"]["files"]["description"]
    assert "Leave out" in schemas["attach_files"]["properties"]["copy_to_invoice"]["description"]
    assert schemas["email_estimate"]["properties"]["attach_files"]["default"] is True
    assert schemas["email_invoice"]["properties"]["attach_files"]["default"] is True
