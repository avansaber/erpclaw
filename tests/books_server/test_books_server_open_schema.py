"""The books server offers open tool schemas.

The chat program drops keys that a closed schema does not declare, so an
unknown key must reach the door, which refuses it by name (``invalid_field``).
"""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_core import door
from erpclaw_core.plugins import disable_plugin, install_plugin
from test_books_server_helpers import build_open, meta, newest_card, tool_payload


def _email_on(engine) -> None:
    """The mail plugin on (one mail connector per books): every action offered."""
    with engine.begin() as conn:
        disable_plugin(conn, "email_folder")
    install_plugin(engine, "email")


def _closed_paths(node, path: str = "") -> list[str]:
    """Dotted paths of every node holding ``additionalProperties: false``."""
    found: list[str] = []
    if isinstance(node, list):
        for index, sub in enumerate(node):
            child = f"{path}[{index}]" if path else f"[{index}]"
            found.extend(_closed_paths(sub, child))
        return found
    if not isinstance(node, dict):
        return found
    if node.get("additionalProperties") is False:
        found.append(path or "<root>")
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, sub in properties.items():
            child = f"{path}.{name}" if path else name
            found.extend(_closed_paths(sub, child))
    for key in ("items", "additionalProperties", "contains", "prefixItems"):
        value = node.get(key)
        if isinstance(value, (dict, list)):
            found.extend(_closed_paths(value, path))
    for key in ("anyOf", "oneOf", "allOf"):
        branches = node.get(key)
        if isinstance(branches, list):
            for index, sub in enumerate(branches):
                child = f"{path}#{index}" if path else f"#{index}"
                found.extend(_closed_paths(sub, child))
    handled = {"properties", "items", "additionalProperties", "contains",
               "prefixItems", "anyOf", "oneOf", "allOf"}
    for key, value in node.items():
        if key in handled or not isinstance(value, (dict, list)):
            continue
        found.extend(_closed_paths(value, f"{path}/{key}" if path else key))
    return found


async def _offered(built) -> dict:
    async with Client(built.mcp_server, mode="legacy") as client:
        listed = await client.list_tools()
    return {tool.name: tool.input_schema for tool in listed.tools}


def test_no_offered_schema_holds_additional_properties_false(engine):
    async def scenario():
        _email_on(engine)
        owner = door.person(engine)
        offered = await _offered(build_open(engine, owner))
        assert "update_email_sender" in offered
        bad = [f"{name}:{path}" for name, schema in sorted(offered.items())
               for path in _closed_paths(schema)]
        assert bad == []
        door_closed = [entry["function"]["name"]
                       for entry in door.tools(engine, owner)
                       if _closed_paths(entry["function"]["parameters"])]
        assert door_closed != []

    asyncio.run(scenario())


def test_unknown_top_level_key_is_refused_by_name_with_no_card(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "add_customer", {"name": "Colour Customer", "colour": "red"},
                meta=meta("s-open-schema"))
            out = tool_payload(result)
            assert out["kind"] == "refusal", out
            assert out["code"] == "invalid_field", out
            assert out["field"] == "colour", out
            assert "colour" in out["text"], out
            result = await client.call_tool("get_approval_status", {},
                                            meta=meta("s-open-schema"))
            assert tool_payload(result) == {"kind": "card_status", "status": "none"}
        assert newest_card(built, "s-open-schema") is None

    asyncio.run(scenario())


def test_unknown_nested_key_is_refused_by_name_with_no_card(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        fields = {"customer": "Acme Corporation",
                  "items": [{"item": "Copper Wire", "quantity": "2", "colour": "red"}]}
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", fields,
                                            meta=meta("s-open-nested"))
        out = tool_payload(result)
        assert out["kind"] == "refusal", out
        assert out["code"] == "invalid_field", out
        assert out["field"] == "items.0.colour", out
        assert "colour" in out["text"], out
        assert newest_card(built, "s-open-nested") is None

    asyncio.run(scenario())
