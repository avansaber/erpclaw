"""The release's hold list: a held tool is not offered and not called.

With a hold list, a held tool is left out of the tool list and of the
loader's index (an area of held tools only is not offered), and a call of
it gets one plain line and changes nothing. With an empty list, the tool
list, the index and the areas are those of before the list. The shipped
list names tools, and names the list may hold for a later part.
"""
from __future__ import annotations

import asyncio
import importlib
import re

from mcp import Client
from mcp.types import Tool

from erpclaw_books_server import areas, held
from erpclaw_books_server.tools import (LOADER_TOOL, STATUS_TOOL, annotations_for,
                                        decimals_as_text, open_schema, status_tool_def,
                                        tool_title)
from erpclaw_core import door
from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY, load_plugins
from test_books_server_helpers import (Notes, build_open, changed, meta, newest_card, picture,
                                       pictures, tool_payload, wait_for)

HELD = "add_customer"
HELD_LINE = "That tool is not part of this release."
LIST_CHANGED = "notifications/tools/list_changed"
LINE = re.compile(r"^(?P<area>[a-z_]+)(?: \((?P<purpose>.*)\))?: (?P<tools>.+)$")
NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def _hold(monkeypatch, names) -> None:
    monkeypatch.setattr(held, "held_tools", lambda: frozenset(names))


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _area_tools(key: str) -> tuple[str, ...]:
    return next(tools for area, _words, tools in areas.AREAS if area == key)


def _list_built_without_the_hold_list(engine, person) -> list[dict]:
    """The loader-off list as it was before the hold list: each offered
    action, then the status tool (full schemas)."""
    found = [Tool(name=entry["function"]["name"], title=tool_title(entry["function"]["name"]),
                  description=entry["function"].get("description"),
                  input_schema=open_schema(decimals_as_text(
                      entry["function"].get("parameters") or {})),
                  annotations=annotations_for(entry["function"]["name"]))
             for entry in door.tools(engine, person)]
    found.append(status_tool_def())
    return [tool.model_dump() for tool in found]


def _offerable_without_the_hold_list(name: str) -> bool:
    contract = REGISTRY.contracts.get(name)
    return contract is not None and not contract.planned and name not in NOT_OFFERED


def _index(tool) -> dict[str, list[str]]:
    """The loader's index: area -> tool names, from its description."""
    lines = tool.description.split("\n")
    assert lines[0] == areas.INTRO
    out = {}
    for line in lines[1:]:
        found = LINE.match(line)
        assert found, line
        assert found["area"] not in out
        out[found["area"]] = found["tools"].split(", ")
    return out


def _by_name(listed) -> dict:
    return {tool.name: tool for tool in listed.tools}


def _the_held_line(result) -> bool:
    return (result.is_error is True and len(result.content) == 1
            and result.content[0].type == "text" and result.content[0].text == HELD_LINE)


def test_the_shipped_list_names_only_tools(monkeypatch):
    load_plugins()
    monkeypatch.setattr(held, "HELD_FILE", held.SHIPPED_FILE)
    names = [line.split("#", 1)[0].strip()
             for line in held.SHIPPED_FILE.read_text(encoding="utf-8").splitlines()]
    names = [name for name in names if name]
    assert names
    assert all(NAME.match(name) for name in names), [n for n in names if not NAME.match(n)]
    assert len(names) == len(set(names)), sorted({n for n in names if names.count(n) > 1})
    assert held.listed(held.HELD_FILE) == tuple(names)
    assert held.held_tools() == frozenset(name for name in names if name in REGISTRY.contracts)
    assert held.HELD_LINE == HELD_LINE


def test_a_list_file_skips_comments_and_ignores_a_name_that_is_no_tool(monkeypatch, tmp_path):
    load_plugins()
    path = tmp_path / "held_tools.txt"
    path.write_text("# held in this release\n"
                    f"  {HELD}   # its stage is not whole\n"
                    "\n"
                    "run_payroll\n"
                    f"{HELD}\n"
                    "# update_email_sender\n", encoding="utf-8")
    monkeypatch.setattr(held, "HELD_FILE", path)
    assert held.listed(path) == (HELD, "run_payroll")
    assert held.held_tools() == frozenset({HELD})


def test_a_held_tool_is_not_listed_and_its_call_is_refused_and_changes_nothing(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        offered = _offered(engine, owner)
        assert HELD in offered
        _hold(monkeypatch, {HELD})
        built = build_open(engine, owner, schema="full")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy") as client:
                listed = await client.list_tools()
                refused = await client.call_tool(HELD, {"name": "Held Customer"},
                                                 meta=meta("s-held"))
                still = await client.call_tool("list_customers", {}, meta=meta("s-held"))
            after = picture(pic)
        names = [tool.name for tool in listed.tools]
        assert HELD not in names
        expected = [tool for tool in _list_built_without_the_hold_list(engine, owner)
                    if tool["name"] != HELD]
        assert [tool.model_dump() for tool in listed.tools] == expected
        assert _the_held_line(refused)
        assert changed(before, after) == {}
        assert newest_card(built, "s-held") is None
        assert tool_payload(still)["kind"] != "error"

    asyncio.run(scenario())


def test_with_the_loader_a_held_tool_is_not_in_the_index_and_an_area_of_held_tools_is_not_offered(
        engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        quotes = _area_tools("quotes_orders")
        holds = {HELD, *quotes}
        offered = _offered(engine, owner)
        assert holds <= set(offered)
        _hold(monkeypatch, holds)
        built = build_open(engine, owner, loader=True, schema="full")
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            listed = _by_name(await client.list_tools())
            index = _index(listed[LOADER_TOOL])
            named = [name for tools in index.values() for name in tools]
            assert sorted(named) == sorted(set(offered) - set(areas.CORE) - holds)
            assert "quotes_orders" not in index and "customers_items" in index
            assert HELD not in index["customers_items"]
            assert listed[LOADER_TOOL].input_schema["properties"]["area"]["enum"] == list(index)
            assert set(listed) == set(areas.CORE) | {STATUS_TOOL, LOADER_TOOL}

            not_loaded = tool_payload(await client.call_tool(
                LOADER_TOOL, {"area": "quotes_orders"}, meta=meta("s-held-loader")))
            assert not_loaded["kind"] == "not_loaded" and not_loaded["area"] == "quotes_orders"
            assert not_loaded["areas"] == list(index)

            task = asyncio.ensure_future(client.call_tool(
                LOADER_TOOL, {"area": "customers_items"}, meta=meta("s-held-loader")))
            await wait_for(lambda: any(getattr(item, "method", "") == LIST_CHANGED
                                       for item in notes.items))
            after = _by_name(await client.list_tools())
            loaded = tool_payload(await asyncio.wait_for(task, 15))
            assert loaded["kind"] == "loaded" and HELD not in loaded["tools"]
            assert loaded["tools"] == index["customers_items"]
            assert HELD not in after and set(index["customers_items"]) <= set(after)

            for name in (HELD, quotes[0]):
                assert _the_held_line(await client.call_tool(
                    name, {}, meta=meta("s-held-loader")))
        assert newest_card(built, "s-held-loader") is None

    asyncio.run(scenario())


def test_an_area_of_held_tools_only_is_no_known_area_and_no_plugin_area(monkeypatch):
    load_plugins()
    assert "email" in areas.known_areas() and areas.plugin_areas("email") == ["email"]
    _hold(monkeypatch, {"update_email_sender"})
    assert "email" not in areas.known_areas()
    assert areas.plugin_areas("email") == []


def test_the_empty_list_keeps_the_list_the_index_and_the_areas_of_before(engine):
    async def scenario():
        owner = door.person(engine)
        offered = _offered(engine, owner)
        off = build_open(engine, owner, schema="full")
        on = build_open(engine, owner, loader=True, schema="full")
        async with Client(off.mcp_server, mode="legacy") as client:
            off_listed = await client.list_tools()
            read = await client.call_tool("list_customers", {}, meta=meta("s-empty"))
        async with Client(on.mcp_server, mode="legacy") as client:
            on_listed = _by_name(await client.list_tools())
        assert held.held_tools() == frozenset()
        assert ([tool.model_dump() for tool in off_listed.tools]
                == _list_built_without_the_hold_list(engine, owner))
        assert not _the_held_line(read) and tool_payload(read)["kind"] != "error"
        grouped = areas.group([name for name in offered if name not in areas.CORE])
        assert on_listed[LOADER_TOOL].description == areas.loader_description(
            [areas.index_line(area, tools) for area, tools in grouped.items()])
        assert set(on_listed) == set(areas.CORE) | {STATUS_TOOL, LOADER_TOOL}

        declared = [key for key, _words, _tools in areas.AREAS]
        known = list(declared)
        for name in REGISTRY.contracts:
            area = areas.area_of(name)
            if area is not None and area not in known and _offerable_without_the_hold_list(name):
                known.append(area)
        assert areas.known_areas() == known
        for plugin in REGISTRY.plugins:
            mine = []
            for name, owner_plugin in REGISTRY.contract_plugin.items():
                area = areas.area_of(name)
                if (owner_plugin == plugin and area is not None and area not in mine
                        and _offerable_without_the_hold_list(name)):
                    mine.append(area)
            assert areas.plugin_areas(plugin) == mine, plugin

    asyncio.run(scenario())


def test_the_held_folder_names_the_lists_read_and_without_it_the_shipped_ones_are_read(
        monkeypatch, tmp_path):
    load_plugins()
    # Each reload sets the names afresh; the undo of the fixture puts the
    # two lists back, this one the folder.
    monkeypatch.setattr(held, "HELD_DIR", held.HELD_DIR)
    (tmp_path / "held_tools.txt").write_text(f"{HELD}  # held here\n", encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_HELD_DIR", str(tmp_path))
    importlib.reload(held)
    assert held.HELD_DIR == tmp_path
    assert held.HELD_FILE == tmp_path / "held_tools.txt"
    assert held.HELD_FIELDS_FILE == tmp_path / "held_fields.txt"
    assert held.listed(held.HELD_FILE) == (HELD,)
    assert held.held_tools() == frozenset({HELD})
    assert not held.HELD_FIELDS_FILE.exists()
    assert held.fields_listed(held.HELD_FIELDS_FILE) == () and held.held_fields() == {}

    shipped = frozenset(name for name in held.listed(held.SHIPPED_FILE)
                        if name in REGISTRY.contracts)
    for unset in ("", None):
        if unset is None:
            monkeypatch.delenv("ERPCLAW_HELD_DIR")
        else:
            monkeypatch.setenv("ERPCLAW_HELD_DIR", unset)
        importlib.reload(held)
        assert held.HELD_DIR is None
        assert held.HELD_FILE == held.SHIPPED_FILE
        assert held.HELD_FIELDS_FILE == held.SHIPPED_FIELDS_FILE
        assert held.held_tools() == shipped
