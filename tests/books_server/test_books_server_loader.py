"""The loader in the books server, with the loader on.

The loader's tests, and the three settings.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest
from conftest import drop_everything, empty_books
from mcp import Client
from sqlalchemy import select, update

from erpclaw_books_server import areas, text
from erpclaw_books_server.app import build_app, main
from erpclaw_books_server.settings import StartupRefused, load
from erpclaw_books_server.tools import (annotations_for, decimals_as_text, open_schema,
                                        status_tool_def, tool_title)
from erpclaw_core import administration, db, dialect, door, setup
from erpclaw_core import models as m
from erpclaw_core.administration import ROLE_SENTENCE
from erpclaw_core.plugins import REGISTRY
from mcp.types import Tool
from test_books_server_helpers import (Elicitation, Notes, asgi_json, build_open,
                                       make_settings, meta, newest_card, tool_payload,
                                       wait_for)
from conftest import PG_URL

LIST_CHANGED = "notifications/tools/list_changed"
LINE = re.compile(r"^(?P<area>[a-z_]+)(?: \((?P<purpose>.*)\))?: (?P<tools>.+)$")
TODAYS_TOOLS = ("A read tool answers at once. A change tool prepares a card, "
                "and a signed-in person answers it on the card page.")
LOADER_SENTENCES = ("Some tools are not loaded: load_tools names them or their areas, and you load one "
                    "before you call it. Say that no tool fits only when your tool list, "
                    "load_tools and switch_on_plugin all have nothing for what the person asks.")
QUOTES = list(next(tools for key, _purpose, tools in areas.AREAS
                   if key == "quotes_orders"))
SETUP_FIELDS = {"name": "Stark Manufacturing", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"}

pytestmark = pytest.mark.usefixtures("full_index")


def _owner_words(engine) -> str:
    """The sentences that follow the tools on marked books for the owner: the role, then the edition on file books."""
    said = " " + text.ROLE_OF_PERSON.format(who="owner", role="owner", sentence=ROLE_SENTENCE["owner"])
    return said + (" " + text.ONE_PERSON if dialect.is_sqlite(engine) else "")


def _list_changed(notes: Notes) -> list:
    return [item for item in notes.items if getattr(item, "method", "") == LIST_CHANGED]


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _todays_list(engine, person, allowed=None) -> list[dict]:
    """The list as the server built it before the loader: each offered
    action, then the status tool."""
    found = []
    for entry in door.tools(engine, person):
        name = entry["function"]["name"]
        if allowed is not None and name not in allowed:
            continue
        found.append(Tool(name=name, title=tool_title(name),
                          description=entry["function"].get("description"),
                          input_schema=open_schema(decimals_as_text(
                              entry["function"].get("parameters") or {})),
                          annotations=annotations_for(name)))
    found.append(status_tool_def())
    return [tool.model_dump() for tool in found]


def _by_name(listed) -> dict:
    return {tool.name: tool for tool in listed.tools}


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


async def _relist_when_told(client, notes: Notes, count: int, task) -> dict:
    """Wait for the count-th notice, check the result still waits, and list again."""
    await wait_for(lambda: len(_list_changed(notes)) >= count)
    assert not task.done(), "the result returned before the chat program relisted"
    return _by_name(await client.list_tools())


def test_list_holds_core_status_and_loader_and_index_names_each_other_tool_once(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, schema="full")
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = _by_name(await client.list_tools())
            instructions = client.instructions
        offered = _offered(engine, owner)
        assert set(areas.CORE) <= set(offered)
        assert set(listed) == set(areas.CORE) | {"get_approval_status", "load_tools"}
        index = _index(listed["load_tools"])
        named = [name for tools in index.values() for name in tools]
        assert len(named) == len(set(named))
        assert sorted(named) == sorted(set(offered) - set(areas.CORE))
        assert not set(named) & set(listed)
        assert listed["load_tools"].input_schema["properties"]["area"]["enum"] == list(index)
        todays = {tool["name"]: tool for tool in _todays_list(engine, owner)}
        for name in [*areas.CORE, "get_approval_status"]:
            assert listed[name].model_dump() == todays[name], name
        assert instructions == built.mcp_server.instructions
        assert instructions.endswith(TODAYS_TOOLS + _owner_words(engine) + " " + LOADER_SENTENCES)

    asyncio.run(scenario())


def test_load_tools_notifies_waits_answers_and_lists_the_area(engine):
    """The notice, the wait, the answer and the new list; a second
    call for the same area; a name that is no area."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, schema="full")
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            before = _by_name(await client.list_tools())
            assert "create_estimate" not in before
            assert _index(before["load_tools"])["quotes_orders"] == QUOTES
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "quotes_orders"}, meta=meta("s-load")))
            after = await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out == {"kind": "loaded", "area": "quotes_orders", "tools": QUOTES,
                           "text": "Ready: quotes (estimates) and sales orders."}
            assert set(QUOTES) <= set(after)
            assert "quotes_orders" not in _index(after["load_tools"])
            todays = {tool["name"]: tool for tool in _todays_list(engine, owner)}
            for name in QUOTES:
                assert after[name].model_dump() == todays[name], name

            again = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "quotes_orders"}, meta=meta("s-load")))
            relisted = await _relist_when_told(client, notes, 2, again)
            assert tool_payload(await asyncio.wait_for(again, 15)) == out
            assert set(relisted) == set(after)

            unknown = tool_payload(await client.call_tool(
                "load_tools", {"area": "payroll"}, meta=meta("s-load")))
            assert unknown == {"kind": "not_loaded", "area": "payroll",
                               "areas": list(_index(after["load_tools"])),
                               "text": "ERPClaw has no tool area called payroll."}
            assert len(_list_changed(notes)) == 2
            assert set(_by_name(await client.list_tools())) == set(after)

    asyncio.run(scenario())


def test_an_area_with_no_offered_tool_is_not_loaded(engine):
    """The email plugin is off in these books: its area has no offered tool."""
    async def scenario():
        owner = door.person(engine)
        assert "update_email_sender" not in _offered(engine, owner)
        built = build_open(engine, owner, loader=True)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            listed = _by_name(await client.list_tools())
            out = tool_payload(await client.call_tool(
                "load_tools", {"area": "email"}, meta=meta("s-email")))
        assert out["kind"] == "not_loaded" and out["area"] == "email"
        assert out["areas"] == list(_index(listed["load_tools"]))
        assert _list_changed(notes) == []

    asyncio.run(scenario())


def test_the_short_index_names_the_same_areas_and_leaves_out_an_area_with_no_offered_tool(engine, monkeypatch):
    """The index that ships with all apps on names the areas and what each is for, and no tool. An area whose tools
    are all held (the email plugin is off in these books) is left out of it, as it is of the long form."""
    async def descriptions():
        owner = door.person(engine)
        assert "update_email_sender" not in _offered(engine, owner)
        built = build_open(engine, owner, loader=True)
        async with Client(built.mcp_server, mode="legacy") as client:
            return _by_name(await client.list_tools())["load_tools"].description

    long_form = asyncio.run(descriptions())
    monkeypatch.setattr(areas, "LOADER_LIMIT", 100)
    short_form = asyncio.run(descriptions())
    long_lines, short_lines = long_form.split("\n")[1:], short_form.split("\n")[1:]
    assert short_form.startswith(areas.INTRO_SHORT) and not short_form.startswith(areas.INTRO)
    assert [line.split(" (")[0] for line in short_lines] == [line.split(" (")[0] for line in long_lines]
    assert "email" not in [line.split(" (")[0] for line in short_lines]
    offered = _offered(engine, door.person(engine))
    assert not [name for name in offered if any(name in line for line in short_lines)], short_lines


def _switch_off_exchange_rates(engine) -> None:
    with engine.begin() as conn:
        done = conn.execute(update(m.plugin_install).where(
            m.plugin_install.c.name == "exchange_rates").values(status="disabled"))
        assert done.rowcount == 1


def test_posted_switch_on_loads_the_plugins_areas_with_one_notice(engine):
    """Posted."""
    async def scenario():
        _switch_off_exchange_rates(engine)
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = _by_name(await client.list_tools())
            index = _index(before["load_tools"])
            assert "get_exchange_rate" not in before
            assert "get_exchange_rate" not in [name for tools in index.values() for name in tools]
            assert "record_journal" in index["ledger"] and "record_journal" not in before
            task = asyncio.ensure_future(client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-switch")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-switch")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            after = await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted" and out["action"] == "switch_on_plugin"
            assert out["data"]["plugin"] == "exchange_rates"
            ledger = [name for name in _offered(engine, owner) if areas.area_of(name) == "ledger"]
            assert "get_exchange_rate" in ledger
            assert set(ledger) <= set(after)
            assert "ledger" not in _index(after["load_tools"])
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_declined_switch_on_loads_nothing(engine):
    """Declined."""
    async def scenario():
        _switch_off_exchange_rates(engine)
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = _by_name(await client.list_tools())
            task = asyncio.ensure_future(client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-decline")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-decline")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/no")
            assert status == 200 and answered["state"] == "declined"
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "declined"
            assert _list_changed(notes) == []
            after = _by_name(await client.list_tools())
        assert set(after) == set(before)
        assert _index(after["load_tools"]) == _index(before["load_tools"])

    asyncio.run(scenario())


def test_refusal_next_action_loads_its_area_before_the_result(engine):
    """The books name add_customer; its area comes in before the
    result returns, with one notice."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, start_areas=("invoices",))
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            before = _by_name(await client.list_tools())
            assert "create_invoice" in before and "add_customer" not in before
            assert "customers_items" in _index(before["load_tools"])
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", {"customer": "Nobody Known Ltd",
                                   "items": [{"item": "Copper Wire", "quantity": "1"}]},
                meta=meta("s-next")))
            after = await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "refusal" and out["code"] == "customer_unknown"
        assert out["next_action"] == "add_customer"
        assert "add_customer" in after and "list_items" in after
        assert "customers_items" not in _index(after["load_tools"])
        assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_direct_call_of_a_tool_not_loaded_runs_and_loads_its_area(engine):
    """An old list on the chat side. The call runs as today; its
    area comes in with one notice. A core read sends none."""
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            before = _by_name(await client.list_tools())
            assert "list_invoices" not in before
            core = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-direct")))
            assert core["kind"] == "read" and _list_changed(notes) == []
            task = asyncio.ensure_future(client.call_tool(
                "list_invoices", {}, meta=meta("s-direct")))
            after = await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "read" and out["action"] == "list_invoices"
            assert "list_invoices" in after and "create_invoice" in after
            assert "invoices" not in _index(after["load_tools"])
            again = tool_payload(await client.call_tool(
                "list_invoices", {}, meta=meta("s-direct")))
            assert again["kind"] == "read"
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_loader_off_and_allow_list_keep_todays_list_and_text(engine, monkeypatch):
    """With the loader off (as the dataclass default) and with an allow list,
    the list and the server text are today's, tool for tool and word for word."""
    for name in ("ERPCLAW_BOOKS_LOADER", "ERPCLAW_BOOKS_START_AREAS", "ERPCLAW_BOOKS_KEPT_FILE"):
        monkeypatch.delenv(name, raising=False)

    async def scenario():
        owner = door.person(engine)
        info = door.books(engine)
        todays_text = (f"Books of {info['company']}. Currency: {info['currency']}. "
                       f"Books date: {info['today']}. " + TODAYS_TOOLS)
        default = load()
        assert (default.loader, default.start_areas, default.kept_file) == (True, (), None)
        assert (make_settings().loader, make_settings().start_areas,
                make_settings().kept_file) == (False, (), None)
        off = build_open(engine, owner, schema="full")
        async with Client(off.mcp_server, mode="legacy") as client:
            listed = [tool.model_dump() for tool in (await client.list_tools()).tools]
            assert client.instructions == todays_text + _owner_words(engine)
            loader_call = tool_payload(await client.call_tool(
                "load_tools", {"area": "invoices"}, meta=meta("s-off")))
        assert listed == _todays_list(engine, owner)
        assert loader_call["kind"] == "nothing_fits" and loader_call["action"] == "load_tools"

        allowed = ("add_customer", "create_invoice")
        for loader in (False, True):
            built = build_open(engine, owner, loader=loader, start_areas=("bank",), tools=allowed, schema="full")
            async with Client(built.mcp_server, mode="legacy") as client:
                listed = [tool.model_dump() for tool in (await client.list_tools()).tools]
                assert client.instructions == todays_text + _owner_words(engine)
                answer = tool_payload(await client.call_tool(
                    "load_tools", {"area": "invoices"}, meta=meta("s-allow")))
            assert listed == _todays_list(engine, owner, allowed)
            assert answer["kind"] == "nothing_fits"
            assert set(answer["actions"]) == set(allowed)

    asyncio.run(scenario())


def test_before_the_set_up_the_list_and_text_are_todays_then_the_core_and_start_areas():
    """Before the set-up; then the posted set-up gives the core,
    the start areas and the loader, with today's one notice."""
    async def scenario(eng):
        owner = door.person(eng)
        built = build_open(eng, owner, loader=True, start_areas=("company",), schema="full")
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = [tool.model_dump() for tool in (await client.list_tools()).tools]
            assert before == _todays_list(eng, owner)
            assert [tool["name"] for tool in before] == ["set_up_company", "get_approval_status"]
            assert client.instructions == text.NOT_SET_UP
            early = tool_payload(await client.call_tool(
                "load_tools", {"area": "invoices"}, meta=meta("s-early")))
            assert early == {"kind": "not_loaded", "area": "invoices", "areas": [],
                             "text": "ERPClaw has no tool area called invoices."}
            task = asyncio.ensure_future(client.call_tool(
                "set_up_company", dict(SETUP_FIELDS), meta=meta("s-setup")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-setup")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            after = await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted" and out["action"] == "set_up_company"
            assert len(_list_changed(notes)) == 1
        offered = _offered(eng, owner)
        company = [name for name in offered if areas.area_of(name) == "company"]
        assert "record_opening_position" in company
        assert set(after) == ((set(areas.CORE) & set(offered)) | set(company)
                              | {"get_approval_status", "load_tools"})
        assert "company" not in _index(after["load_tools"])

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        asyncio.run(scenario(eng))
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_viewer_gets_an_index_of_read_tools_only(engine):
    """A viewer (read rights only)."""
    async def scenario():
        with engine.begin() as conn:
            company_id = conn.execute(select(m.company.c.id)).scalar_one()
            administration.add_principal(conn, "vera", ["view"], [company_id])
        viewer = door.person(engine, "vera")
        built = build_app(engine, settings=make_settings(loader=True),
                          person_resolver=lambda ctx: door.person(engine, "vera"))
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            listed = _by_name(await client.list_tools())
            index = _index(listed["load_tools"])
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "invoices"}, meta=meta("s-viewer")))
            await _relist_when_told(client, notes, 1, task)
            out = tool_payload(await asyncio.wait_for(task, 15))
        named = [name for tools in index.values() for name in tools]
        assert named and all(REGISTRY.contracts[name].effect == "read" for name in named)
        offered = _offered(engine, viewer)
        assert sorted(named) == sorted(set(offered) - set(areas.CORE))
        assert set(listed) == (set(areas.CORE) & set(offered)) | {"get_approval_status", "load_tools"}
        assert "switch_on_plugin" not in listed
        assert out["kind"] == "loaded"
        assert out["tools"] == index["invoices"]
        assert all(REGISTRY.contracts[name].effect == "read" for name in out["tools"])

    asyncio.run(scenario())


def test_start_areas_are_in_the_first_list(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
        monkeypatch.setenv("ERPCLAW_BOOKS_START_AREAS", " invoices ,, customers_items ")
        settings = load()
        assert settings.loader is True
        assert settings.start_areas == ("invoices", "customers_items")
        built = build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = _by_name(await client.list_tools())
        index = _index(listed["load_tools"])
        assert "invoices" not in index and "customers_items" not in index
        assert {"create_invoice", "add_customer", "list_items"} <= set(listed)
        assert "create_estimate" not in listed and "quotes_orders" in index

    asyncio.run(scenario())


def test_loader_setting_takes_on_or_off_and_refuses_anything_else(monkeypatch):
    for raw, expected in (("on", True), ("off", False), (" on ", True), ("", True)):
        monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", raw)
        assert load().loader is expected, raw
    monkeypatch.delenv("ERPCLAW_BOOKS_LOADER")
    assert load().loader is True
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "yes")
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_LOADER"):
        load()
    assert main([]) == 2


def test_kept_file_setting_names_a_path(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_BOOKS_KEPT_FILE", str(tmp_path / "kept.json"))
    assert load().kept_file == tmp_path / "kept.json"
    monkeypatch.setenv("ERPCLAW_BOOKS_KEPT_FILE", "  ")
    assert load().kept_file is None


def test_unknown_start_area_refuses_to_start(engine, monkeypatch):
    with pytest.raises(StartupRefused, match="payroll"):
        build_open(engine, door.person(engine), loader=True, start_areas=("invoices", "payroll"))
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    monkeypatch.setenv("ERPCLAW_BOOKS_START_AREAS", "invoices,payroll")
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert main([]) == 2
