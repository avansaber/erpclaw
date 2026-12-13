"""The release's held fields: a held setting is not offered and a call naming it is refused.

With a held-fields list, each held field is left out of its tool's offered
input (a copy: the door's own entry keeps it), and a call that names one
gets one plain line about the setting and changes nothing. A tool with no
held field is offered as it was. With an empty list, the tool list is that
of before the list. The shipped list names input fields of tools, a
top-level field or a field of each line of a list input, each with its
words.
"""
from __future__ import annotations

import asyncio
import re

from mcp import Client
from mcp.types import Tool
from sqlalchemy import select

from erpclaw_books_server import held
from erpclaw_books_server.tools import (annotations_for, decimals_as_text, not_held,
                                        open_schema, status_tool_def, tool_title)
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY, load_plugins
from test_books_server_helpers import (Elicitation, asgi_json, build_open, changed, meta,
                                       newest_card, picture, pictures, tool_payload, wait_for)

TOOL = "add_item"
FIELD = "lot_tracked"
WORDS = "lot tracking"
HELD_TOOL_LINE = "That tool is not offered here; nothing was done."
LIMIT = 30
ENTRY = re.compile(r"^(?P<tool>[a-z][a-z0-9_]*)\.(?:(?P<list>[a-z][a-z0-9_]*)\.)?"
                   r"(?P<field>[a-z][a-z0-9_]*)\s+(?P<words>\S.*)$")


def _hold_fields(monkeypatch, fields: dict[str, dict[str, str]]) -> None:
    monkeypatch.setattr(held, "held_fields", lambda: fields)


def _list_file(monkeypatch, tmp_path, text: str) -> None:
    path = tmp_path / "held_fields.txt"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(held, "HELD_FIELDS_FILE", path)


def _line_properties(list_schema) -> dict:
    """The properties of one line of a list input: of its items, or of the
    items of the array branch of its anyOf; none when it is no list of
    objects."""
    if not isinstance(list_schema, dict):
        return {}
    branches = [list_schema, *(list_schema.get("anyOf") or [])]
    for branch in branches:
        if isinstance(branch, dict) and branch.get("type") == "array":
            items = branch.get("items")
            if isinstance(items, dict) and isinstance(items.get("properties"), dict):
                return items["properties"]
    return {}


def _entry(entries: list[dict], name: str) -> dict:
    return next(entry for entry in entries if entry["function"]["name"] == name)


def _tool_def(entry: dict) -> dict:
    """One offered tool as the server builds it, with its full schema."""
    name = entry["function"]["name"]
    return Tool(name=name, title=tool_title(name),
                description=entry["function"].get("description"),
                input_schema=open_schema(decimals_as_text(entry["function"].get("parameters") or {})),
                annotations=annotations_for(name)).model_dump()


def _list_built_without_held_fields(engine, person) -> list[dict]:
    """The loader-off list as it was before the held fields: each offered
    action, then the status tool (full schemas)."""
    return [_tool_def(entry) for entry in door.tools(engine, person)] + [
        status_tool_def().model_dump()]


def _line(result) -> str:
    assert result.is_error is True
    assert len(result.content) == 1 and result.content[0].type == "text"
    return result.content[0].text


def _items_named(engine, name: str) -> list:
    with engine.connect() as conn:
        return list(conn.execute(select(m.item.c.id).where(m.item.c.name == name)).scalars())


def test_the_shipped_list_names_only_fields_of_tools(monkeypatch):
    load_plugins()
    monkeypatch.setattr(held, "HELD_FIELDS_FILE", held.SHIPPED_FIELDS_FILE)
    entries = [line.split("#", 1)[0].strip() for line in
               held.SHIPPED_FIELDS_FILE.read_text(encoding="utf-8").splitlines()]
    entries = [entry for entry in entries if entry]
    expected: dict[str, dict[str, str]] = {}
    for entry in entries:
        found = ENTRY.match(entry)
        assert found, entry
        tool, field, words = found["tool"], found["field"], found["words"]
        assert tool in REGISTRY.contracts, entry
        properties = REGISTRY.contracts[tool].tool_schema()["function"]["parameters"]["properties"]
        if found["list"]:
            properties = _line_properties(properties.get(found["list"]))
            field = f"{found['list']}.{field}"
        assert field.rpartition(".")[2] in properties, entry
        assert field not in expected.get(tool, {}), entry
        expected.setdefault(tool, {})[field] = " ".join(words.split())
    assert held.held_fields() == expected
    assert [list(fields.items()) for fields in held.held_fields().values()] == [
        list(fields.items()) for fields in expected.values()]
    assert held.SHIPPED_FIELDS_FILE.parent == held.SHIPPED_FILE.parent


def test_a_held_field_is_left_out_of_the_offered_schema_and_the_door_entry_keeps_it(
        engine, monkeypatch):
    owner = door.person(engine)
    entries = door.tools(engine, owner)
    own = _entry(entries, TOOL)
    own_parameters = own["function"]["parameters"]
    assert FIELD in own_parameters["properties"]
    before = {"properties": dict(own_parameters["properties"]),
              "required": list(own_parameters.get("required", []))}
    _hold_fields(monkeypatch, {TOOL: {FIELD: WORDS}})

    offered = not_held(entries)
    assert [entry["function"]["name"] for entry in offered] == [
        entry["function"]["name"] for entry in entries]
    mine = _entry(offered, TOOL)
    parameters = mine["function"]["parameters"]
    assert FIELD not in parameters["properties"]
    assert FIELD not in parameters.get("required", [])
    assert parameters["properties"] == {key: value for key, value
                                        in before["properties"].items() if key != FIELD}
    assert parameters.get("required", []) == before["required"]
    assert {key: value for key, value in parameters.items() if key != "properties"} == {
        key: value for key, value in own_parameters.items() if key != "properties"}
    assert {key: value for key, value in mine["function"].items() if key != "parameters"} == {
        key: value for key, value in own["function"].items() if key != "parameters"}

    assert mine is not own
    assert own["function"]["parameters"] is own_parameters
    assert FIELD in own_parameters["properties"]
    assert own_parameters["properties"] == before["properties"]
    for kept, door_entry in zip(offered, entries):
        if door_entry["function"]["name"] != TOOL:
            assert kept is door_entry


def test_a_held_required_field_leaves_the_required_list_too(engine, monkeypatch):
    owner = door.person(engine)
    entries = door.tools(engine, owner)
    own = _entry(entries, TOOL)["function"]["parameters"]
    assert "name" in own["required"]
    _hold_fields(monkeypatch, {TOOL: {"name": "the name"}})
    parameters = _entry(not_held(entries), TOOL)["function"]["parameters"]
    assert "name" not in parameters["properties"]
    assert "name" not in parameters.get("required", [])
    assert [key for key in own["required"] if key != "name"] == parameters.get("required", [])
    assert "name" in own["required"] and "name" in own["properties"]


def test_the_offered_list_leaves_out_a_held_field_and_keeps_every_other_schema(
        engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        _hold_fields(monkeypatch, {TOOL: {FIELD: WORDS}})
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = [tool.model_dump() for tool in (await client.list_tools()).tools]
        before = _list_built_without_held_fields(engine, owner)
        assert [tool["name"] for tool in listed] == [tool["name"] for tool in before]
        for tool, was in zip(listed, before):
            if tool["name"] != TOOL:
                assert tool == was
                continue
            assert FIELD in was["input_schema"]["properties"]
            assert FIELD not in tool["input_schema"]["properties"]
            assert FIELD not in tool["input_schema"].get("required", [])
            assert tool["input_schema"]["properties"] == {
                key: value for key, value in was["input_schema"]["properties"].items()
                if key != FIELD}
            assert ({key: value for key, value in tool.items() if key != "input_schema"}
                    == {key: value for key, value in was.items() if key != "input_schema"})

    asyncio.run(scenario())


def test_a_call_naming_a_held_field_is_refused_and_changes_nothing(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        _hold_fields(monkeypatch, {TOOL: {FIELD: WORDS}})
        built = build_open(engine, owner, schema="full")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy") as client:
                refused = await client.call_tool(
                    TOOL, {"name": "Held Lot Widget", "price": "12.00", FIELD: True},
                    meta=meta("s-held-field"))
                refused_false = await client.call_tool(
                    TOOL, {"name": "Held Lot Widget", "price": "12.00", FIELD: False},
                    meta=meta("s-held-field"))
            after = picture(pic)
        assert _line(refused) == "The setting lot tracking is not offered here; leave it out."
        assert _line(refused_false) == "The setting lot tracking is not offered here; leave it out."
        assert changed(before, after) == {}
        assert newest_card(built, "s-held-field") is None
        assert _items_named(engine, "Held Lot Widget") == []

    asyncio.run(scenario())


def test_a_call_without_the_held_field_works_as_before(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        _hold_fields(monkeypatch, {TOOL: {FIELD: WORDS}})
        built = build_open(engine, owner, schema="full")
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                TOOL, {"name": "Unheld Widget", "price": "12.00"},
                meta=meta("s-unheld-field")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-unheld-field")
            assert card is not None
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            out = tool_payload(await asyncio.wait_for(task, LIMIT))
            assert out["kind"] == "posted"
        assert len(_items_named(engine, "Unheld Widget")) == 1

    asyncio.run(scenario())


def test_a_held_tool_still_gets_its_own_line(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        monkeypatch.setattr(held, "held_tools", lambda: frozenset({"add_customer", TOOL}))
        _hold_fields(monkeypatch, {TOOL: {FIELD: WORDS}})
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = [tool.name for tool in (await client.list_tools()).tools]
            customer = await client.call_tool("add_customer", {"name": "Held Customer"},
                                              meta=meta("s-held-both"))
            item = await client.call_tool(TOOL, {"name": "Held Widget", FIELD: True},
                                          meta=meta("s-held-both"))
        assert "add_customer" not in listed and TOOL not in listed
        assert _line(customer) == HELD_TOOL_LINE
        assert _line(item) == HELD_TOOL_LINE
        assert newest_card(built, "s-held-both") is None

    asyncio.run(scenario())


def test_a_line_with_no_words_answers_with_the_field_name(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path, f"{TOOL}.{FIELD}\n")
        assert held.held_fields() == {TOOL: {FIELD: "lot tracked"}}
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            refused = await client.call_tool(TOOL, {"name": "Bare Widget", FIELD: True},
                                             meta=meta("s-bare-field"))
        assert _line(refused) == "The setting lot tracked is not offered here; leave it out."
        assert newest_card(built, "s-bare-field") is None

    asyncio.run(scenario())


def test_the_first_held_field_named_in_the_list_order_answers(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path,
                   f"{TOOL}.serial_tracked serial numbers\n{TOOL}.{FIELD} {WORDS}\n")
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            refused = await client.call_tool(
                TOOL, {"name": "Both Widget", FIELD: True, "serial_tracked": True},
                meta=meta("s-first-field"))
        assert _line(refused) == "The setting serial numbers is not offered here; leave it out."

    asyncio.run(scenario())


def test_a_list_file_skips_comments_and_ignores_an_unknown_tool_or_field(
        engine, monkeypatch, tmp_path):
    _list_file(monkeypatch, tmp_path,
               "# held in this release\n"
               "\n"
               f"  {TOOL}.{FIELD}   lot   tracking   # not whole yet\n"
               "no_such_tool.lot_tracked lot tracking\n"
               f"{TOOL}.no_such_field some setting\n"
               "create_invoice.item the item of a line\n"
               "create_invoice.items.item.name the item of a line\n"
               f"{TOOL} no field\n"
               f".{FIELD} no tool\n"
               f"{TOOL}.{FIELD} said again\n"
               f"# {TOOL}.serial_tracked serial numbers\n"
               f"{TOOL}.shelf_life_days\n")
    assert held.fields_listed(held.HELD_FIELDS_FILE)[0] == (TOOL, FIELD, WORDS)
    assert held.held_fields() == {TOOL: {FIELD: WORDS, "shelf_life_days": "shelf life days"}}
    assert list(held.held_fields()[TOOL]) == [FIELD, "shelf_life_days"]

    owner = door.person(engine)
    entries = door.tools(engine, owner)
    offered = not_held(entries)
    for kept, door_entry in zip(offered, entries, strict=True):
        if door_entry["function"]["name"] == TOOL:
            properties = kept["function"]["parameters"]["properties"]
            assert FIELD not in properties and "shelf_life_days" not in properties
        else:
            assert kept is door_entry


def test_with_the_shipped_list_the_tool_list_is_that_of_before(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        assert held.held_fields() == {}
        assert ([tool.model_dump() for tool in listed.tools]
                == _list_built_without_held_fields(engine, owner))
        entries = door.tools(engine, owner)
        assert all(kept is entry for kept, entry in zip(not_held(entries), entries, strict=True))

    asyncio.run(scenario())
