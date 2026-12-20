"""The tool list, and the tools allow-list."""
from __future__ import annotations

import asyncio

import pytest
from mcp import Client

from erpclaw_books_server.app import build_app, main
from erpclaw_books_server.settings import Settings, StartupRefused
from erpclaw_books_server.tools import decimals_as_text, open_schema
from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY
from test_books_server_helpers import build_open, make_settings
from conftest import PG_URL


def _expected_names(engine, person):
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def test_list_holds_door_tools_and_status_with_marks(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert set(tools) == set(_expected_names(engine, owner)) | {"get_approval_status"}
        status = tools["get_approval_status"]
        assert status.title == "Get approval status"
        assert (status.annotations.read_only_hint is True
                and status.annotations.destructive_hint is False
                and status.annotations.idempotent_hint is True
                and status.annotations.open_world_hint is False)
        app_titles = {
            "list_plugins": "List apps",
            "switch_on_plugin": "Switch on app",
            "switch_off_plugin": "Switch off app",
        }
        for entry in door.tools(engine, owner):
            name = entry["function"]["name"]
            tool = tools[name]
            words = name.replace("_", " ")
            assert tool.title == app_titles.get(name, words[:1].upper() + words[1:]), name
            assert tool.description == entry["function"]["description"]
            assert tool.input_schema == open_schema(decimals_as_text(entry["function"]["parameters"]))
            assert tool.output_schema is None
            marks = tool.annotations
            assert (marks.read_only_hint, marks.destructive_hint,
                    marks.idempotent_hint, marks.open_world_hint) != (None, None, None, None)
            contract = REGISTRY.contracts[name]
            plugin = REGISTRY.plugins[REGISTRY.contract_plugin[name]]
            network = bool(plugin.manifest.capabilities.network)
            if contract.effect == "read":
                assert (marks.read_only_hint, marks.destructive_hint,
                        marks.idempotent_hint) == (True, False, True), name
            else:
                assert (marks.read_only_hint, marks.idempotent_hint) == (False, False), name
                assert marks.destructive_hint == (contract.effect == "destructive"), name
            assert marks.open_world_hint == network, name

    asyncio.run(scenario())


def test_list_title_capitalizes_first_letter(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        by_name = {tool.name: tool for tool in listed.tools}
        assert by_name["create_invoice"].title == "Create invoice"

    asyncio.run(scenario())


def test_tools_allow_list_offers_two_actions_and_status(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        monkeypatch.setenv("ERPCLAW_BOOKS_TOOLS", "add_customer, create_invoice")
        from erpclaw_books_server.settings import load

        built = build_app(engine, settings=load(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            assert names == {"add_customer", "create_invoice", "get_approval_status"}
            result = await client.call_tool("get_metric", {"metric": "receivables"},
                                            meta={"ai.opencode/sessionID": "s-filtered"})
        import json

        payload = json.loads(result.content[0].text)
        assert result.is_error is False
        assert payload["kind"] == "nothing_fits" and payload["action"] == "get_metric"
        assert set(payload["actions"]) == {"add_customer", "create_invoice"}

    asyncio.run(scenario())


def test_tools_allow_list_ignores_spaces_and_empty_parts(engine, monkeypatch):
    from erpclaw_books_server.settings import load

    monkeypatch.setenv("ERPCLAW_BOOKS_TOOLS", "  add_customer ,, create_invoice  , ")
    assert load().tools == ("add_customer", "create_invoice")
    monkeypatch.setenv("ERPCLAW_BOOKS_TOOLS", "   ")
    assert load().tools is None
    monkeypatch.delenv("ERPCLAW_BOOKS_TOOLS", raising=False)
    assert load().tools is None


def test_unknown_tool_name_refuses_to_start(engine, monkeypatch):
    import os

    monkeypatch.setenv("ERPCLAW_BOOKS_TOOLS", "add_customer, run_payroll")
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    with pytest.raises(StartupRefused, match="run_payroll"):
        build_open(engine, door.person(engine), tools=("add_customer", "run_payroll"))
    assert main([]) == 2
