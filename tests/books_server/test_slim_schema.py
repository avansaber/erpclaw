"""The offered schemas lose ``default: null`` and the limits.

The door checks every limit and fills every default whatever the schema
says; an optional field is optional without ``"default": null``. The books
server offers each tool's schema through ``slim_schema`` after
``open_schema(decimals_as_text(...))``, unless ``ERPCLAW_BOOKS_SCHEMA=full``
(the rollback) serves today's full schema.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from mcp import Client
from mcp.types import Tool

from erpclaw_books_server.app import main
from erpclaw_books_server.settings import StartupRefused, load
from erpclaw_books_server.tools import (annotations_for, decimals_as_text, open_schema,
                                        slim_schema, status_tool_def, tool_title)
from erpclaw_core import door
from test_books_server_helpers import build_open, make_settings, meta, newest_card, tool_payload

LIMIT_KEYS = ("maxLength", "minLength", "maxItems", "minItems",
              "max_digits", "decimal_places")


def _forbidden_paths(node, path: str = "") -> list[str]:
    """Dotted paths holding ``"default": null`` or one of the limit keys."""
    found: list[str] = []
    if isinstance(node, list):
        for index, sub in enumerate(node):
            child = f"{path}[{index}]" if path else f"[{index}]"
            found.extend(_forbidden_paths(sub, child))
        return found
    if not isinstance(node, dict):
        return found
    if "default" in node and node["default"] is None:
        found.append((path or "<root>") + ":default")
    for key in LIMIT_KEYS:
        if key in node:
            found.append((path or "<root>") + ":" + key)
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            child = f"{path}.{key}" if path else key
            found.extend(_forbidden_paths(value, child))
    return found


def _required_map(node, path: str = "") -> dict:
    """Every ``required`` list by dotted path, through objects and unions."""
    found = {}
    if isinstance(node, list):
        for index, sub in enumerate(node):
            child = f"{path}[{index}]" if path else f"[{index}]"
            found.update(_required_map(sub, child))
        return found
    if not isinstance(node, dict):
        return found
    if "required" in node:
        found[path or "<root>"] = list(node["required"])
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            child = f"{path}.{key}" if path else key
            found.update(_required_map(value, child))
    return found


def _full_schema(parameters: dict) -> dict:
    """One tool's schema as offered before slimming."""
    return open_schema(decimals_as_text(parameters or {}))


def _todays_list(engine, person) -> list[dict]:
    """The tools/list of before slimming: each offered action, then the status tool."""
    found = []
    for entry in door.tools(engine, person):
        name = entry["function"]["name"]
        found.append(Tool(name=name, title=tool_title(name),
                          description=entry["function"].get("description"),
                          input_schema=_full_schema(entry["function"].get("parameters")),
                          annotations=annotations_for(name)))
    found.append(status_tool_def())
    return [tool.model_dump() for tool in found]


async def _offered(built) -> list[dict]:
    async with Client(built.mcp_server, mode="legacy") as client:
        listed = await client.list_tools()
    return [tool.model_dump() for tool in listed.tools]


def test_slim_schema_drops_null_defaults_and_limits_keeps_the_rest():
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 200,
                     "description": "The name."},
            "code": {"type": ["string", "null"], "default": None, "maxLength": 10,
                     "pattern": "^[A-Z0-9.-]*$",
                     "description": "A short code, e.g. DEPT."},
            "kind": {"type": "string", "enum": ["a", "b"], "default": "a",
                     "description": "Which kind."},
            "count": {"type": "integer", "default": 0},
            "flag": {"type": "boolean", "default": False},
            "note": {"type": "string", "default": ""},
            "tags": {"type": "array", "default": None, "minItems": 1, "maxItems": 5,
                     "items": {"type": "string", "maxLength": 40}},
            "lines": {"type": "array",
                      "items": {"type": "object",
                                "properties": {
                                    "item": {"type": "string", "minLength": 1},
                                    "quantity": {"type": "string", "default": None}},
                                "required": ["item"]}},
            "price": {"type": "string", "max_digits": 18, "decimal_places": 4,
                      "default": None, "description": "A decimal number as text."},
            "when": {"anyOf": [{"type": "string"}, {"type": "null"}],
                     "default": None, "description": "Maybe a date."},
            "choice": {"anyOf": [{"type": "string", "maxLength": 5, "default": None},
                                 {"type": "null", "default": None}],
                       "description": "One of two."},
        },
        "required": ["name"],
    }
    before = copy.deepcopy(schema)
    out = slim_schema(schema)
    assert schema == before
    assert out is not schema
    assert _forbidden_paths(out) == []
    assert _forbidden_paths(schema) != []
    props = out["properties"]
    # The null type stays wherever it was; only the default key goes.
    assert props["code"]["type"] == ["string", "null"]
    assert props["when"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert props["choice"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    # Non-null defaults stay, even falsy ones: the card shows them.
    assert props["kind"]["default"] == "a"
    assert props["count"]["default"] == 0
    assert props["flag"]["default"] is False
    assert props["note"]["default"] == ""
    # Names, descriptions, required, enum, pattern and types stay.
    assert set(props) == set(schema["properties"])
    assert props["name"] == {"type": "string", "description": "The name."}
    assert props["code"]["pattern"] == "^[A-Z0-9.-]*$"
    assert props["code"]["description"] == "A short code, e.g. DEPT."
    assert props["kind"]["enum"] == ["a", "b"]
    assert props["tags"]["items"] == {"type": "string"}
    assert props["lines"]["items"]["required"] == ["item"]
    assert props["lines"]["items"]["properties"]["item"] == {"type": "string"}
    assert out["required"] == ["name"]
    assert out["type"] == "object"


def test_schema_setting_defaults_to_slim_full_is_the_rollback(monkeypatch):
    monkeypatch.delenv("ERPCLAW_BOOKS_SCHEMA", raising=False)
    assert load().schema == "slim"
    assert make_settings().schema == "slim"
    for raw, expected in (("", "slim"), ("slim", "slim"),
                          (" full ", "full"), ("full", "full")):
        monkeypatch.setenv("ERPCLAW_BOOKS_SCHEMA", raw)
        assert load().schema == expected, raw
    monkeypatch.setenv("ERPCLAW_BOOKS_SCHEMA", "everything")
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_SCHEMA"):
        load()
    assert main([]) == 2


def test_offered_list_by_default_holds_no_null_default_or_limit(engine):
    async def scenario():
        owner = door.person(engine)
        slim = {tool["name"]: tool for tool in await _offered(build_open(engine, owner))}
        today = {tool["name"]: tool for tool in _todays_list(engine, owner)}
        assert sorted(slim) == sorted(today)
        assert len(slim) == len(today)
        assert _forbidden_paths({"tools": list(slim.values())}) == []
        assert _forbidden_paths({"tools": list(today.values())}) != []
        for name, tool in slim.items():
            full = today[name]
            assert tool["description"] == full["description"], name
            assert tool["title"] == full["title"], name
            assert tool["input_schema"] == slim_schema(full["input_schema"]), name
            assert _required_map(tool["input_schema"]) == _required_map(full["input_schema"]), name

    asyncio.run(scenario())


def test_full_setting_serves_todays_list_byte_for_byte(engine):
    async def scenario():
        owner = door.person(engine)
        offered = await _offered(build_open(engine, owner, schema="full"))
        today = _todays_list(engine, owner)
        assert [json.dumps(tool, sort_keys=True) for tool in offered] == [
            json.dumps(tool, sort_keys=True) for tool in today]

    asyncio.run(scenario())


def test_over_long_value_is_refused_with_the_same_code_under_both_settings(engine):
    async def scenario():
        owner = door.person(engine)
        fields = {"name": "Project", "code": "D0123456789"}
        slim_built = build_open(engine, owner)
        async with Client(slim_built.mcp_server, mode="legacy") as client:
            slim_out = tool_payload(await client.call_tool(
                "add_dimension_kind", fields, meta=meta("s-long")))
        assert slim_out["kind"] == "refusal", slim_out
        assert slim_out["code"] == "invalid_field", slim_out
        assert slim_out["field"] == "code", slim_out
        assert newest_card(slim_built, "s-long") is None
        full_built = build_open(engine, owner, schema="full")
        async with Client(full_built.mcp_server, mode="legacy") as client:
            full_out = tool_payload(await client.call_tool(
                "add_dimension_kind", fields, meta=meta("s-long")))
        assert full_out == slim_out

    asyncio.run(scenario())


def test_omitted_null_default_field_is_accepted_as_today(engine):
    async def scenario():
        owner = door.person(engine)
        slim_built = build_open(engine, owner)
        async with Client(slim_built.mcp_server, mode="legacy") as client:
            slim_out = tool_payload(await client.call_tool(
                "add_dimension_kind", {"name": "Department"},
                meta=meta("s-omitted")))
        assert slim_out["kind"] == "card_waits", slim_out
        assert slim_out["action"] == "add_dimension_kind", slim_out
        slim_card = newest_card(slim_built, "s-omitted")
        assert slim_card is not None and slim_card.action == "add_dimension_kind"
        full_built = build_open(engine, owner, schema="full")
        async with Client(full_built.mcp_server, mode="legacy") as client:
            full_out = tool_payload(await client.call_tool(
                "add_dimension_kind", {"name": "Department"},
                meta=meta("s-omitted")))
        assert full_out["kind"] == slim_out["kind"]
        assert full_out["action"] == slim_out["action"]
        full_card = newest_card(full_built, "s-omitted")
        assert full_card is not None and full_card.action == slim_card.action
        assert full_card.card["fields"] == slim_card.card["fields"]
        assert slim_card.card["fields"]["name"] == "Department"

    asyncio.run(scenario())
