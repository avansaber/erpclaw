"""The release's held line fields: one field of each line of a tool is held.

A held-fields line ``<tool>.<list>.<field>`` names a field of each object in
the tool's input list ``<list>``. The offered schema leaves that field out of
the line (a copy: the door's own entry keeps it), and a call with any line
that names the field, whatever its value, gets one plain line about the
setting and changes nothing. A ``<tool>.<field>`` line holds a top-level
field as before; any other dotted line is ignored.
"""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_books_server import held
from erpclaw_books_server.tools import not_held
from erpclaw_core import door
from erpclaw_core.plugins import load_plugins
from test_books_server_helpers import (Elicitation, asgi_json, build_open, changed, meta,
                                       newest_card, picture, pictures, tool_payload, wait_for)

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
LOT_LINE = "create_invoice.items.lot the lot of a line\n"
LOT_WORDS = "The setting the lot of a line is not offered here; leave it out."
LIMIT = 30


def _list_file(monkeypatch, tmp_path, text: str) -> None:
    path = tmp_path / "held_fields.txt"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(held, "HELD_FIELDS_FILE", path)


def _entry(entries: list[dict], name: str) -> dict:
    return next(entry for entry in entries if entry["function"]["name"] == name)


def _line_schema(list_schema: dict) -> dict:
    """The schema of one line of a list input: its items, or the items of
    the array branch of its anyOf."""
    if list_schema.get("type") == "array":
        return list_schema["items"]
    return next(branch["items"] for branch in list_schema["anyOf"]
                if branch.get("type") == "array")


def _line(result) -> str:
    assert result.is_error is True
    assert len(result.content) == 1 and result.content[0].type == "text"
    return result.content[0].text


def test_a_held_line_field_is_read_from_the_list(monkeypatch, tmp_path):
    load_plugins()
    _list_file(monkeypatch, tmp_path, LOT_LINE)
    assert held.held_fields() == {"create_invoice": {"items.lot": "the lot of a line"}}


def test_a_held_line_field_leaves_each_line_of_the_offered_schema(engine, monkeypatch, tmp_path):
    owner = door.person(engine)
    entries = door.tools(engine, owner)
    own = _entry(entries, "create_invoice")
    own_parameters = own["function"]["parameters"]
    own_items = own_parameters["properties"]["items"]
    own_line = _line_schema(own_items)
    own_line_properties = own_line["properties"]
    assert "lot" in own_line_properties
    before_line = dict(own_line_properties)
    before_top = dict(own_parameters["properties"])
    _list_file(monkeypatch, tmp_path, LOT_LINE)

    offered = not_held(entries)
    assert [entry["function"]["name"] for entry in offered] == [
        entry["function"]["name"] for entry in entries]
    mine = _entry(offered, "create_invoice")
    parameters = mine["function"]["parameters"]
    line = _line_schema(parameters["properties"]["items"])
    assert "lot" not in line["properties"]
    assert line["properties"] == {key: value for key, value in before_line.items() if key != "lot"}
    assert line.get("required", []) == own_line.get("required", [])
    assert ({key: value for key, value in line.items() if key not in ("properties", "required")}
            == {key: value for key, value in own_line.items() if key not in ("properties", "required")})
    assert list(parameters["properties"]) == list(own_parameters["properties"])
    for key, value in parameters["properties"].items():
        if key != "items":
            assert value is own_parameters["properties"][key]
    assert parameters.get("required", []) == own_parameters.get("required", [])

    assert mine is not own
    assert own["function"]["parameters"] is own_parameters
    assert own_parameters["properties"] == before_top
    assert own_parameters["properties"]["items"] is own_items
    assert _line_schema(own_items) is own_line
    assert own_line["properties"] is own_line_properties
    assert "lot" in own_line_properties and own_line_properties == before_line
    for kept, door_entry in zip(offered, entries, strict=True):
        if door_entry["function"]["name"] != "create_invoice":
            assert kept is door_entry


def test_a_held_required_line_field_leaves_the_line_required_list(engine, monkeypatch, tmp_path):
    owner = door.person(engine)
    entries = door.tools(engine, owner)
    own_line = _line_schema(_entry(entries, "create_invoice")["function"]["parameters"]
                            ["properties"]["items"])
    assert "item" in own_line["required"] and "item" in own_line["properties"]
    _list_file(monkeypatch, tmp_path, "create_invoice.items.item the item of a line\n")
    line = _line_schema(_entry(not_held(entries), "create_invoice")["function"]["parameters"]
                        ["properties"]["items"])
    assert "item" not in line["properties"]
    assert "item" not in line.get("required", [])
    assert line.get("required", []) == [key for key in own_line["required"] if key != "item"]
    assert "item" in own_line["required"] and "item" in own_line["properties"]


def test_a_held_line_field_in_an_optional_list_is_left_out(engine, monkeypatch, tmp_path):
    owner = door.person(engine)
    entries = door.tools(engine, owner)
    own_items = _entry(entries, "deliver_order")["function"]["parameters"]["properties"]["items"]
    own_line = _line_schema(own_items)
    assert "serial" in own_line["properties"]
    _list_file(monkeypatch, tmp_path, "deliver_order.items.serial serial numbers\n")
    assert held.held_fields() == {"deliver_order": {"items.serial": "serial numbers"}}
    items = _entry(not_held(entries), "deliver_order")["function"]["parameters"]["properties"]["items"]
    line = _line_schema(items)
    assert "serial" not in line["properties"]
    assert line["properties"] == {key: value for key, value in own_line["properties"].items()
                                  if key != "serial"}
    assert {key: value for key, value in items.items() if key not in ("items", "anyOf")} == {
        key: value for key, value in own_items.items() if key not in ("items", "anyOf")}
    if "anyOf" in own_items:
        assert [branch for branch in items["anyOf"] if branch.get("type") != "array"] == [
            branch for branch in own_items["anyOf"] if branch.get("type") != "array"]
    assert "serial" in own_line["properties"]


def test_a_held_line_field_in_an_array_branch_of_any_of_is_left_out(monkeypatch):
    """The same list given as an array or null: the array branch loses the
    field, the null branch is the same object, the entry given is kept."""
    null = {"type": "null"}
    line = {"type": "object", "properties": {"item": {"type": "string"}, "bin": {"type": "string"}},
            "required": ["item", "bin"]}
    branch = {"type": "array", "items": line}
    entry = {"type": "function", "function": {"name": "a_tool", "description": "d", "parameters": {
        "type": "object", "properties": {"lines": {"anyOf": [branch, null], "default": None},
                                         "order": {"type": "string"}},
        "required": ["order"]}}}
    kept = held.without_fields(entry, {"lines.bin": "bin"})
    lines = kept["function"]["parameters"]["properties"]["lines"]
    assert lines["anyOf"][1] is null
    assert lines["anyOf"][0]["items"] == {"type": "object", "properties": {"item": {"type": "string"}},
                                          "required": ["item"]}
    assert lines["default"] is None
    assert kept["function"]["parameters"]["properties"]["order"] is entry["function"]["parameters"][
        "properties"]["order"]
    assert kept["function"]["parameters"]["required"] == ["order"]
    assert branch["items"] is line and line["required"] == ["item", "bin"] and "bin" in line["properties"]
    assert entry["function"]["parameters"]["properties"]["lines"]["anyOf"][0] is branch
    no_field = held.without_fields(entry, {"lines.bin": "bin", "lines.item": "item"})
    emptied = no_field["function"]["parameters"]["properties"]["lines"]["anyOf"][0]["items"]
    assert emptied == {"type": "object", "properties": {}}


def test_a_call_naming_a_held_line_field_in_any_line_is_refused_and_changes_nothing(
        engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path, LOT_LINE)
        built = build_open(engine, owner, schema="full")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy") as client:
                refused = await client.call_tool(
                    "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": "2"},
                               {"item": "Copper Wire", "quantity": "1", "lot": "A-1"}]},
                    meta=meta("s-held-line"))
            after = picture(pic)
        assert _line(refused) == LOT_WORDS
        assert changed(before, after) == {}
        assert newest_card(built, "s-held-line") is None

    asyncio.run(scenario())


def test_a_line_field_set_to_null_is_still_refused(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path, LOT_LINE)
        built = build_open(engine, owner, schema="full")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy") as client:
                refused = await client.call_tool(
                    "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": "2"},
                               {"item": "Copper Wire", "quantity": "1", "lot": None}]},
                    meta=meta("s-held-line-null"))
            after = picture(pic)
        assert _line(refused) == LOT_WORDS
        assert changed(before, after) == {}
        assert newest_card(built, "s-held-line-null") is None

    asyncio.run(scenario())


def test_a_call_with_no_line_naming_the_held_field_goes_on(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path, LOT_LINE)
        built = build_open(engine, owner, schema="full")
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", INVOICE, meta=meta("s-unheld-line")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-unheld-line")
            assert card is not None
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            result = await asyncio.wait_for(task, LIMIT)
            assert not (result.is_error and result.content
                        and result.content[0].text == LOT_WORDS)
            out = tool_payload(result)
            assert out["kind"] == "posted"

    asyncio.run(scenario())


def test_the_first_held_setting_in_the_list_order_answers(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path,
                   "create_invoice.items.serial serial numbers\n"
                   "create_invoice.no_tax the tax switch\n")
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            refused = await client.call_tool(
                "create_invoice",
                {"customer": "Acme Corporation", "no_tax": True,
                 "items": [{"item": "Copper Wire", "quantity": "1", "serial": "B-1"}]},
                meta=meta("s-first-line"))
        assert _line(refused) == "The setting serial numbers is not offered here; leave it out."
        assert newest_card(built, "s-first-line") is None

    asyncio.run(scenario())


def test_a_line_with_no_words_answers_with_the_line_field_name(monkeypatch, tmp_path):
    load_plugins()
    _list_file(monkeypatch, tmp_path, "receive_purchase_order.lines.bin\n")
    assert held.held_fields()["receive_purchase_order"] == {"lines.bin": "bin"}


def test_other_dotted_lines_are_ignored(monkeypatch, tmp_path):
    load_plugins()
    _list_file(monkeypatch, tmp_path,
               "create_invoice.items.no_such_field x\n"
               "create_invoice.customer.name x\n"
               "create_invoice.items.lot.more x\n"
               "no_such_tool.items.lot x\n"
               "create_invoice.item x\n"
               "create_invoice.items. x\n"
               "create_invoice..lot x\n")
    assert held.held_fields() == {}


def test_a_top_level_line_holds_what_it_held(engine, monkeypatch, tmp_path):
    async def scenario():
        owner = door.person(engine)
        _list_file(monkeypatch, tmp_path, "create_invoice.items the lines\n")
        assert held.held_fields() == {"create_invoice": {"items": "the lines"}}
        entries = door.tools(engine, owner)
        own = _entry(entries, "create_invoice")["function"]["parameters"]
        assert "items" in own["properties"] and own["required"] == ["customer"]
        parameters = _entry(not_held(entries), "create_invoice")["function"]["parameters"]
        assert "items" not in parameters["properties"]
        assert parameters["required"] == ["customer"]
        assert "items" in own["properties"] and own["required"] == ["customer"]
        built = build_open(engine, owner, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            refused = await client.call_tool("create_invoice", INVOICE, meta=meta("s-held-lines"))
        assert _line(refused) == "The setting the lines is not offered here; leave it out."
        assert newest_card(built, "s-held-lines") is None
        # a held field that the form requires leaves the required list too
        other = tmp_path / "other"  # a list file is read once for each path
        other.mkdir()
        _list_file(monkeypatch, other, "create_invoice.customer the customer\n")
        without = _entry(not_held(entries), "create_invoice")["function"]["parameters"]
        assert "customer" not in without["properties"] and "customer" not in without.get("required", [])
        assert "customer" in own["properties"] and own["required"] == ["customer"]

    asyncio.run(scenario())
